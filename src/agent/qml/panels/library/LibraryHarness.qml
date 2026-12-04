/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import QtQuick.Window
import "../.."
import ".."

// Development harness for the library browser (preview only: it reads chat.fixture, which only the preview's MockChat
// has). Loads LibraryPanel and runs the scenario named by the fixture key "harness":
//   "actions"  select, extend, rate, rename and tag through the real code paths, open the context menu, then grab the
//              whole window (pop-ups included) to fixture key "harnessOut"
//   "scroll"   scroll the grid from top to bottom and back, logging frame times (frameSwapped intervals)
//   "skim"     skim across the current clip frame by frame (the same sprite offset path as pointer hover), logging frame times
//   "list"     switch to the list view with a selection
//   "refresh"  scroll the grid while library.get is re-fetched every 400 ms (an ingest refresh), logging frame times
//              and whether the delegates survive a refresh (same item objects before and after)
// Run with agentic/dev/qml-preview.sh panels/library/LibraryHarness.qml --fixture F --delay 6000 (the scenario
// finishes before the grab).
Item {
    id: h
    anchors.fill: parent
    readonly property string scenario: (chat.fixture && chat.fixture.harness) || "actions"
    LibraryPanel { id: panel; anchors.fill: parent }
    readonly property var browser: panel.browser

    property var frames: []
    property real lastT: 0
    property bool measuring: false
    Connections {
        target: h.Window.window
        function onFrameSwapped() {
            if (!h.measuring) return
            var t = Date.now()
            if (h.lastT > 0) { h.frames.push(t - h.lastT); if (t - h.lastT > 50) console.log("HARNESS slow frame " + (t - h.lastT) + "ms at drive " + h.drive.toFixed(3) + " frame " + h.frames.length) }
            h.lastT = t
        }
    }
    function report(what) {
        var f = frames.slice().sort(function (a, b) { return a - b })
        if (!f.length) { console.log("HARNESS " + what + ": no frames"); return }
        var sum = 0; for (var i = 0; i < f.length; ++i) sum += f[i]
        var p95 = f[Math.floor(f.length * 0.95)], max = f[f.length - 1], slow = f.filter(function (x) { return x > 25 }).length
        console.log("HARNESS " + what + ": frames=" + f.length + " mean=" + (sum / f.length).toFixed(2) + "ms p95=" + p95 + "ms max=" + max + "ms over25ms=" + slow)
    }
    function later(ms, fn) { var t = Qt.createQmlObject("import QtQuick; Timer {}", h); t.interval = ms; t.triggered.connect(function () { fn(); t.destroy() }); t.start() }

    // a steady animation source, so frames are produced even when nothing else changes
    property real drive: 0
    NumberAnimation on drive { id: driver; running: false; from: 0; to: 1; duration: 2000 }
    onDriveChanged: {
        if (!measuring) return
        if (scenario === "scroll" || scenario === "refresh") {
            var grid = h.findGrid(browser)
            if (grid) grid.contentY = Math.max(0, (grid.contentHeight - grid.height) * (drive < 0.5 ? drive * 2 : 2 - drive * 2))
        } else if (scenario === "skim") {
            browser.keySkim = Math.min(0.999, drive)
        }
    }
    function findGrid(it) {
        for (var i = 0; i < it.children.length; ++i) {
            var c = it.children[i]
            if (c.cellWidth !== undefined && c.visible) return c
            var r = findGrid(c)
            if (r) return r
        }
        return null
    }

    Timer {
        interval: 900; running: true
        onTriggered: {
            var b = h.browser
            if (h.scenario === "actions") {
                b.clickSelect(1, 0)
                b.clickSelect(4, Qt.ShiftModifier)
                b.rate(b.selectedClips(), 1)
                b.addToTimeline(b.selectedClips())
                h.later(250, function () {
                    b.tag(b.selectedClips(), ["keeper"], [])
                    b.finishRename(b.lib.byId["C0100"], "Lake – first light.MP4")
                    b.keySkim = 0.6
                    b.takeFocus()
                })
                if (chat.fixture.menu) h.later(600, function () { var it = h.findGrid(b).itemAtIndex(2); b.openMenu(it, it.width * 0.6, it.height * 0.4) })
                h.later(1100, function () { for (var i = 0; i < chat.callLog.length; ++i) console.log("HARNESS call " + chat.callLog[i].tool + " " + JSON.stringify(chat.callLog[i].args)) })
                h.later(1200, function () {
                    if (!chat.fixture.harnessOut) return
                    h.Window.window.contentItem.grabToImage(function (r) { r.saveToFile(chat.fixture.harnessOut); console.log("HARNESS wrote " + chat.fixture.harnessOut) },
                                                           Qt.size(h.Window.window.width * 2, h.Window.window.height * 2))
                })
            } else if (h.scenario === "keys") {
                b.viewMode = "grid"
                b.takeFocus()
                function key(k, m) { var e = { key: k, modifiers: m || 0, accepted: false }; b.handleKey(e)
                    console.log("HARNESS key " + k + " mods " + (m || 0) + " -> current " + b.currentIndex + " selected " + b.selCount + " renaming '" + b.renamingId + "' keySkim " + b.keySkim.toFixed(2) + " accepted " + e.accepted) }
                key(Qt.Key_Right); key(Qt.Key_Right); key(Qt.Key_Down); key(Qt.Key_Right, Qt.ShiftModifier); key(Qt.Key_Right, Qt.ShiftModifier)
                key(Qt.Key_A, Qt.ControlModifier); key(Qt.Key_Escape); key(Qt.Key_Home); key(Qt.Key_Period); key(Qt.Key_Period); key(Qt.Key_Escape)
                key(Qt.Key_F); key(Qt.Key_U); key(Qt.Key_Space); key(Qt.Key_End); key(Qt.Key_Return)
                h.later(500, function () { for (var i = 0; i < chat.callLog.length; ++i) console.log("HARNESS call " + chat.callLog[i].tool + " " + JSON.stringify(chat.callLog[i].args)) })
            } else if (h.scenario === "list") {
                b.viewMode = "list"
                b.clickSelect(2, 0); b.clickSelect(3, Qt.ControlModifier)
                b.rate([b.lib.byId["C0101"]], -1)
            } else if (h.scenario === "refresh") {
                var g = h.findGrid(b), before = g.itemAtIndex(0)
                panel.fetch()
                h.later(400, function () {
                    console.log("HARNESS refresh keeps delegates: " + (g.itemAtIndex(0) === before) + " clips " + b.visibleClips.length)
                    h.frames = []; h.lastT = 0; h.measuring = true
                    driver.start()
                    var n = 0
                    function again() { if (n++ < 5) { panel.fetch(); h.later(400, again) } }
                    again()
                    h.later(2300, function () { h.measuring = false; h.report("refresh") })
                })
            } else {
                b.clickSelect(0, 0)
                h.frames = []; h.lastT = 0; h.measuring = true
                driver.start()
                h.later(2300, function () { h.measuring = false; h.report(h.scenario) })
            }
        }
    }
}
