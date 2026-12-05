/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import QtQuick.Layouts
import QtCore
import ".."
import "../controls"
import "../controls/Tools.js" as Tools
import "library"
import "library/LibraryData.js" as LD

// The library browser pinned under the chat header (ChatView.qml loads this file while the library is expanded).
// Fetches the library with the tool library.get when it appears, when chat.library changes and, while an ingest is
// running, every few seconds; the parsing (LD.normalise) runs once per result, never on scroll or hover.
// States: loading (first fetch), empty (nothing ingested: drop prompt), ingesting (progress line, placeholders fill in),
// error (what failed, Try again), ready.
Rectangle {
    id: panel
    objectName: "libraryPanel"
    color: Theme.panel
    implicitHeight: docBar.height + Theme.controlHeight + Theme.chipHeight + 3 * Theme.space3 + Theme.rowHeight
                    + 2 * (Math.round(Theme.thumbWidth * 9 / 16) + Theme.rowHeight + Theme.fontSizeMeta + Theme.space5) + Theme.space5

    readonly property alias browser: libBrowser
    property var lib: LD.normalise(null)
    property string phase: "loading"         // loading | ready | empty | error
    property string error: ""
    property int fetchSerial: 0
    readonly property int pendingCount: {
        var n = 0
        for (var i = 0; i < lib.clips.length; ++i) if (lib.clips[i].pending) n++
        return n
    }

    function fetch() {
        var serial = ++fetchSerial
        Tools.call(chat, "library.get", { id: chat.library && chat.library.id ? chat.library.id : "" }).then(function (r) {
            if (serial !== panel.fetchSerial) return
            var raw = r && r.clips ? r : (r ? r.library : null)
            if (!raw || !raw.clips || raw.clips.length === 0) { panel.phase = "empty"; panel.lib = LD.normalise(null); return }
            panel.lib = LD.normalise(raw, function (rel) { return Qt.resolvedUrl(rel).toString() })
            panel.phase = "ready"
        }, function (e) {
            if (serial !== panel.fetchSerial) return
            panel.error = String(e)
            panel.phase = panel.lib.clips.length ? "ready" : "error"      // keep showing what we had
            if (panel.phase === "ready") libBrowser.say("Couldn't refresh your footage; what you see is unchanged. Try again", "danger")
        })
    }
    Component.onCompleted: { fetch(); fetchDocuments() }
    Connections { target: chat; function onLibraryChanged() { refetch.restart(); panel.fetchDocuments() } }
    Timer { id: refetch; interval: 250; onTriggered: panel.fetch() }
    Timer { interval: 3000; repeat: true; running: panel.lib.state === "running" && panel.visible; onTriggered: panel.fetch() }

    Settings {   // view state survives folding the library (this item is destroyed) and restarts
        id: settings
        category: "agentLibraryPanel"
        property string state: "{}"
    }

    // the library's documents (one per frame format): the switcher. Click to open that document.
    property var documents: []
    function fetchDocuments() {
        Tools.call(chat, "library.documents", {}).then(function (r) { panel.documents = r && r.documents ? r.documents : [] }, function () {})
    }
    function docLabel(d) {
        var p = d.profile || {}
        var r = p.width && p.height ? p.width / p.height : 0
        var shape = Math.abs(r - 16 / 9) < 0.01 ? "16:9" : r ? r.toFixed(2) + ":1" : (p.display_aspect || "")
        return shape + " · " + (d.sequences ? d.sequences.length : 0) + ((d.sequences && d.sequences.length === 1) ? " shoot" : " shoots")
    }
    RowLayout {
        id: docBar
        objectName: "libraryDocuments"
        visible: panel.documents.length > 1
        anchors { left: parent.left; right: parent.right; top: parent.top; leftMargin: Theme.space4; rightMargin: Theme.space4 }
        height: visible ? Theme.controlHeight + Theme.space2 : 0
        spacing: Theme.space3
        UiText { role: "meta"; text: "Frame shape" }
        Segmented {
            id: docSeg
            Accessible.name: "Frame shapes"
            model: panel.documents.map(function (d) { return { text: panel.docLabel(d) } })
            currentIndex: { for (var i = 0; i < panel.documents.length; ++i) if (panel.documents[i].current) return i; return -1 }
            onActivated: (i) => {
                var d = panel.documents[i]
                Tools.call(chat, "library.open_document", { document: d.id }).then(function () { panel.fetchDocuments() },
                    function (e) { libBrowser.say("That didn't open; nothing changed. Try again", "danger"); panel.fetchDocuments() })
            }
        }
        Item { Layout.fillWidth: true }
    }

    LibraryBrowser {
        id: libBrowser
        anchors { left: parent.left; right: parent.right; bottom: parent.bottom; top: docBar.bottom }
        visible: panel.phase === "ready"
        lib: panel.lib
        caller: function (tool, args) { return Tools.call(chat, tool, args) }
        initial: { try { return JSON.parse(settings.state) } catch (e) { return ({}) } }
        onViewStateChanged: (s) => settings.state = JSON.stringify(s)
        editable: true
    }

    // ingest progress over the top of the browser (thin, does not move the layout)
    Rectangle {
        visible: panel.phase === "ready" && panel.lib.state === "running"
        anchors { left: parent.left; right: parent.right; bottom: parent.bottom; bottomMargin: Theme.rowHeight + Theme.borderWidth }
        height: Theme.rowHeight
        color: Theme.bar
        RowLayout {
            anchors { fill: parent; leftMargin: Theme.space4; rightMargin: Theme.space4 }
            spacing: Theme.space3
            Spinner { running: parent.visible; color: Theme.agentMark }
            UiText {
                text: "Getting to know your footage · " + (panel.lib.clips.length - panel.pendingCount) + " of " + panel.lib.clips.length + " shots ready"
            }
            ProgressBar {
                Layout.fillWidth: true
                tone: "agent"
                value: panel.lib.clips.length ? (panel.lib.clips.length - panel.pendingCount) / panel.lib.clips.length : 0
            }
        }
    }

    // loading: skeleton wells where the pictures will be, so the panel does not jump when they arrive
    Item {
        anchors.fill: parent
        visible: panel.phase === "loading"
        Grid {
            x: Theme.space4; y: Theme.controlHeight + 2 * Theme.space3
            columns: Math.max(1, Math.floor((panel.width - 2 * Theme.space4) / (Theme.thumbWidth + Theme.space4)))
            spacing: Theme.space4
            Repeater {
                model: 8
                Column {
                    spacing: Theme.space2
                    Rectangle { width: Theme.thumbWidth; height: Theme.thumbHeight; radius: Theme.radiusFrame; color: Theme.well }
                    Rectangle { width: Theme.thumbWidth * 0.6; height: Theme.fontSizeMeta; radius: Theme.radiusSmall; color: Theme.panelAlt }
                }
            }
        }
        Row {
            anchors { left: parent.left; leftMargin: Theme.space4; top: parent.top; topMargin: Theme.space3 }
            spacing: Theme.space3
            Spinner { running: panel.phase === "loading" }
            UiText { text: "Loading your footage" }
        }
    }

    EmptyState {
        anchors.centerIn: parent
        width: Math.min(parent.width - 2 * Theme.margin, Theme.cardMaxWidth / 2)
        visible: panel.phase === "empty"
        icon: "drop"
        title: "No footage yet"
        text: "Drop footage anywhere on the chat. The assistant sorts it into shoots and scenes while you describe the film."
    }
    EmptyState {
        anchors.centerIn: parent
        width: Math.min(parent.width - 2 * Theme.margin, Theme.cardMaxWidth / 2)
        visible: panel.phase === "error"
        icon: "warning"
        title: "Your footage couldn't be shown"
        text: "The conversation and the film are not affected. Try again"
        Button { text: "Try again"; onClicked: { panel.phase = "loading"; panel.fetch() } }
    }
}
