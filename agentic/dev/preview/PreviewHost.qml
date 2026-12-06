/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import QtQuick.Window

// Standalone preview of a chat QML file with the MockChat (see agentic/dev/qml-preview.sh).
// Arguments after "--": --target URL --fixture PATH --size WxH --out PNG --delay MS --scale N [--live]
Window {
    id: win
    readonly property var opts: parse(Qt.application.arguments)
    width: opts.w
    height: opts.h
    visible: true
    color: opts.appearance === "light" ? "#faf9f7" : "#1c1b1a"
    title: "chat preview"

    function parse(argv) {
        var o = { target: "", fixture: "", w: 520, h: 900, out: "", delay: 700, scale: 2, live: false, appearance: "" }
        var i = argv.indexOf("--")
        for (i = i + 1; i > 0 && i < argv.length; ++i) {
            var a = argv[i]
            if (a === "--target") o.target = argv[++i]
            else if (a === "--fixture") o.fixture = argv[++i]
            else if (a === "--size") { var s = argv[++i].split("x"); o.w = parseInt(s[0]); o.h = parseInt(s[1]) }
            else if (a === "--out") o.out = argv[++i]
            else if (a === "--delay") o.delay = parseInt(argv[++i])
            else if (a === "--scale") o.scale = parseFloat(argv[++i])
            else if (a === "--live") o.live = true
            else if (a === "--appearance") o.appearance = argv[++i]
        }
        return o
    }

    MockChat { id: chat; appearance: win.opts.appearance === "light" ? "light" : "dark" }   // the loaded file finds "chat" by name, as in the application

    Rectangle {
        id: stage
        anchors.fill: parent
        color: win.color      // the grab includes the background
        Loader {
            id: loader
            anchors.fill: isCard ? undefined : parent
            x: isCard ? 12 : 0
            y: isCard ? 12 : 0
            width: isCard ? parent.width - 24 : parent.width
            property bool isCard: /Card\.qml$/.test(win.opts.target)
            onStatusChanged: if (status === Loader.Error) { console.error("PREVIEW: could not load " + win.opts.target); Qt.exit(2) }
        }
    }

    Component.onCompleted: {
        if (opts.fixture.length) {
            var xhr = new XMLHttpRequest()
            xhr.open("GET", "file://" + opts.fixture, false)
            xhr.send()
            try { chat.loadFixture(JSON.parse(xhr.responseText)) } catch (e) { console.error("PREVIEW: fixture: " + e); Qt.exit(2) }
        }
        chat.qmlBase = opts.target.substring(0, opts.target.lastIndexOf("/") + 1)
        if (loader.isCard) {
            var m = null
            for (var i = 0; i < chat.messages.count; ++i) if (chat.messages.get(i).kind === "card") { m = chat.messages.get(i); break }
            loader.setSource(opts.target, m ? { cardId: m.id, kind: m.card, payload: JSON.parse(m.payload), cardState: m.state || "live",
                                                ui: JSON.parse(m.ui), taskId: m.taskId } : {})
        } else {
            loader.source = opts.target
        }
        if (!opts.live) grabTimer.start()
    }
    Timer {
        id: grabTimer
        interval: win.opts.delay
        onTriggered: stage.grabToImage(function (result) {
            if (!result.saveToFile(win.opts.out)) { console.error("PREVIEW: could not write " + win.opts.out); Qt.exit(3); return }
            console.log("PREVIEW: wrote " + win.opts.out + " " + Math.round(win.width * win.opts.scale) + "x" + Math.round(win.height * win.opts.scale))
            Qt.exit(0)
        }, Qt.size(win.width * win.opts.scale, win.height * win.opts.scale))
    }
    Timer { interval: 15000; running: !win.opts.live; onTriggered: { console.error("PREVIEW: timed out"); Qt.exit(4) } }
}
