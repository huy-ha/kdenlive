/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import QtQuick.Layouts
import ".."
import "../controls"
import "../panels/library"
import "../panels/library/LibraryData.js" as LD

// A selection of clips the agent wants to show ("these 6 clips have the baby in close-up"): the library browser without
// its tree, limited to payload.clips, with the same skimming, selection, drag to the timeline and context menu.
// payload: {title, subtitle, summary, clips: [clip ids], library?: library.json object (otherwise library.get is
//           called), view?: "grid" | "list"}
// ui (persisted): {view, thumb, tags, expanded, pinned}
CardFrame {
    id: card
    title: payload.title || "Shots"
    subtitle: payload.subtitle || ((payload.clips || []).length + " shots")
    summary: payload.summary || ""
    icon: "library"

    property var lib: LD.normalise(null)
    property string phase: "loading"
    property string error: ""
    function load() {
        if (payload.library) {
            lib = LD.normalise(payload.library, function (rel) { return Qt.resolvedUrl(rel).toString() })
            phase = "ready"
            return
        }
        phase = lib.clips.length ? "ready" : "loading"
        card.call("library.get", {}).then(function (r) {
            var raw = r && r.clips ? r : (r ? r.library : null)
            card.lib = LD.normalise(raw, function (rel) { return Qt.resolvedUrl(rel).toString() })
            card.phase = "ready"
        }, function (e) { card.error = String(e); card.phase = "error" })
    }
    Component.onCompleted: load()

    actions: [
        Button {   // the obvious next step for "these are the clips you asked for"
            visible: card.expanded && card.phase === "ready" && browser.visibleClips.length > 0
            variant: "quiet"
            small: true
            icon: "plus"
            text: browser.selCount > 0 ? "Add " + browser.selCount + " to timeline" : "Add all to timeline"
            tooltip: browser.selCount > 0 ? "Add the selected shots to the end of the cut" : "Add these shots to the end of the cut, in this order"
            shortcut: "E"
            onClicked: browser.addToTimeline(browser.selCount > 0 ? browser.selectedClips()
                                                                  : browser.visibleClips.map(function (x) { return browser.lib.byId[x.id] || x }))
        },
        IconButton {   // the browser's own toolbar is hidden for small selections; keep the view switch reachable
            visible: browser.compact && card.expanded
            icon: browser.viewMode === "grid" ? "list" : "grid"
            tooltip: browser.viewMode === "grid" ? "Show as list" : "Show as grid"
            onClicked: browser.viewMode = browser.viewMode === "grid" ? "list" : "grid"
        }
    ]


    ColumnLayout {
        width: parent.width
        spacing: 0
        LibraryBrowser {
            id: browser
            Layout.fillWidth: true
            Layout.leftMargin: -Theme.margin + Theme.space1
            Layout.rightMargin: -Theme.margin + Theme.space1
            visible: card.phase === "ready"
            lib: card.lib
            restrictTo: card.payload.clips || []
            showTreeOption: false
            editable: card.interactive
            maxBodyHeight: 2 * (Math.round(Theme.thumbWidth * 9 / 16) + Theme.rowHeight + Theme.fontSizeMeta + Theme.space5) + Theme.space4
            caller: function (tool, args) { return card.call(tool, args) }
            initial: ({ view: card.ui.view || card.payload.view || "grid", thumb: card.ui.thumb || Theme.thumbWidth,
                        tags: card.ui.tags || [] })
            onViewStateChanged: (s) => card.saveUi({ view: s.view, thumb: s.thumb, tags: s.tags })
            onClipOpened: (c) => card.emitEvent("opened", { clip: c.id })
        }
        RowLayout {
            visible: card.phase !== "ready"
            Layout.fillWidth: true
            Layout.preferredHeight: Theme.controlHeightLarge
            spacing: Theme.space3
            Spinner { visible: card.phase === "loading"; running: visible }
            Icon { visible: card.phase === "error"; name: "warning"; color: Theme.danger }
            UiText {
                Layout.fillWidth: true
                color: card.phase === "error" ? Theme.danger : Theme.text2
                text: card.phase === "error" ? "Couldn't show these shots; nothing changed. Try again" : "Loading " + (card.payload.clips || []).length + " shots"
            }
            Button { visible: card.phase === "error"; text: "Try again"; onClicked: card.load() }
        }
    }
}
