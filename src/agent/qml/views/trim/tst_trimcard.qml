/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import QtTest
import "../../cards"

// Interaction tests of the trim card against the preview's MockChat (keys, drag, modes, limits, failures, reset,
// play, navigation) plus a frame-time measurement while dragging. Run with qmltestrunner inside the Craft
// environment: views/trim/run-tests.sh.
Item {
    id: root
    width: 784; height: 640

    Loader { id: mockLoader; source: Qt.resolvedUrl("../../../../../agentic/dev/preview/MockChat.qml") }
    property var chat: mockLoader.item

    function fixture(name) {
        var xhr = new XMLHttpRequest()
        xhr.open("GET", Qt.resolvedUrl("../../dev/fixtures/trim-" + name + ".json"), false)
        xhr.send()
        return JSON.parse(xhr.responseText)
    }
    Component { id: cardComponent; TrimCard { width: root.width - 24; x: 12; y: 12; animateAppear: false } }

    TestCase {
        id: t
        name: "TrimCard"
        when: windowShown && root.chat !== null
        property var card: null

        function make(name, tools) {
            var f = fixture(name)
            if (tools) for (var k in tools) f.toolResponses[k] = tools[k]
            chat.loadFixture(f)
            chat.callLog = []
            var m = f.messages[0]
            card = createTemporaryObject(cardComponent, root, { cardId: "k1", kind: "trim", payload: m.payload, ui: m.ui || {}, cardState: m.state })
            waitForRendering(card)
            wait(200)
            return card
        }
        function calls(tool) { return chat.callLog.filter(function (c) { return c.tool === tool }) }
        function lanes() { return findChild(card, "trimLanes") }

        function test_1_keys_coalesce_into_one_call() {
            make("typical")
            var pad = findChild(card, "trimPad"); pad.forceActiveFocus()
            tryCompare(pad, "activeFocus", true, 2000)
            keyClick(Qt.Key_Period); keyClick(Qt.Key_Period); keyClick(Qt.Key_Period)
            compare(card.live, 3)
            tryCompare(card, "live", 0, 2000)
            var c = calls("sequence.trim_cut")
            compare(c.length, 1, "three quick nudges = one undoable call")
            compare(c[0].args.delta, 3); compare(c[0].args.mode, "roll")
            compare(card.dOut, 3); compare(card.dIn, 3); compare(card.seqDelta, 0)
            pad.forceActiveFocus(); tryCompare(pad, "activeFocus", true, 2000)   // other windows on a busy machine
            keyClick(Qt.Key_Comma, Qt.ShiftModifier)
            compare(card.live, -5, "live after Shift+, (focus: " + pad.activeFocus + ")")
            tryCompare(card, "live", 0, 2000)
            compare(calls("sequence.trim_cut").length, 2)
            compare(card.dOut, -2)
            tryVerify(function () { return card.notice.indexOf("Rolled the cut 5 frames earlier") === 0 }, 1000)
        }
        function test_2_drag_is_one_call_and_measures_frames() {
            make("typical")
            var l = lanes()
            var win = l.Window.window
            wait(300)
            var swaps = 0
            var conn = function () { swaps++ }
            win.frameSwapped.connect(conn)
            var x0 = l.width / 2, y = l.height / 2
            mousePress(l, x0, y)
            var js = 0, lat = [], steps = 40, missed = 0
            for (var i = 1; i <= steps; ++i) {     // one frame of edit per step: every step changes the picture
                var n0 = swaps, tt = Date.now()
                mouseMove(l, x0 - i * l.ppf, y)
                js += Date.now() - tt
                while (swaps === n0 && Date.now() - tt < 1000) wait(1)
                if (swaps > n0) lat.push(Date.now() - tt); else missed++
            }
            verify(card.dragging)
            var expect = card.clampLive(Math.round(-steps * l.ppf / l.ppf))
            compare(card.live, expect)
            mouseRelease(l, x0 - steps * l.ppf, y)
            win.frameSwapped.disconnect(conn)
            var c = calls("sequence.trim_cut")
            compare(c.length, 1, "a drag = one call")
            compare(c[0].args.delta, expect)
            lat.sort(function (a, b) { return a - b })
            verify(lat.length > steps / 2, "frames were rendered")
            console.log("PERF drag: " + steps + " one-frame moves; event handling mean " + (js / steps).toFixed(2)
                        + " ms; move -> next frame on screen: median " + lat[Math.floor(lat.length / 2)] + " ms, p95 "
                        + lat[Math.floor(lat.length * 0.95)] + " ms, max " + lat[lat.length - 1] + " ms; no frame within 1 s: " + missed)
        }
        function test_3_ripple_out_and_limits() {
            make("typical")
            card.setMode(1)
            for (var i = 0; i < 12; ++i) card.nudge(5)      // 60 frames wanted, the media has 48 after the cut
            compare(card.live, 48)
            verify(card.limitText.indexOf("No more media after C015") === 0, card.limitText)
            tryCompare(card, "live", 0, 2000)
            compare(card.dOut, 48); compare(card.dIn, 0); compare(card.seqDelta, 48)
            compare(card.seqText(card.seqDelta), "Sequence gets 48 frames longer")
            card.setMode(2)
            card.nudge(5)
            compare(card.seqDelta, 43)
            compare(card.inFrame, 65)
        }
        function test_4_failure_reverts() {
            make("typical", { "sequence.trim_cut": { ok: false, error: "C016 is on a locked track (V1)" } })
            card.nudge(-1)
            tryVerify(function () { return card.errorText.length > 0 }, 2000)
            compare(card.dOut, 0); compare(card.dIn, 0)
            verify(card.errorText.indexOf("locked track") > 0)
        }
        function test_5_reset_play_navigate() {
            make("applied")
            compare(card.dOut, -3)
            card.resetCut()
            var c = calls("sequence.trim_cut")
            compare(c.length, 1); compare(c[0].args.mode, "set"); compare(c[0].args.outEnd, 412); compare(c[0].args.inStart, 60)
            compare(card.dOut, 0)
            card.playAround()
            var pr = calls("monitor.play_range")
            compare(pr.length, 1); compare(pr[0].args.from, 4321 - 48); compare(pr[0].args.to, 4321 + 48)
            card.navigate(1)
            verify(card.navigating)
            tryCompare(card, "navigating", false, 2000)
            compare(card.cut.id, "cut-8"); compare(card.outName, "C016"); compare(card.inName, "C017")
        }
        function test_7_overlapping_commits_are_queued() {
            make("typical")
            card.nudge(2); card.commit()
            card.nudge(1); card.commit()
            compare(calls("sequence.trim_cut").length, 1, "one trim_cut in flight at a time")
            compare(card.dOut, 3, "both changes shown optimistically")
            tryVerify(function () { return calls("sequence.trim_cut").length === 2 && !card.trimInFlight }, 2000)
            compare(card.dOut, 3); compare(card.confOut, 3)
            var c = calls("sequence.trim_cut")
            compare(c[1].args.expectOutEnd, c[0].args.expectOutEnd + 2, "second call states the confirmed base")
        }
        function test_8_failure_drops_queued_changes() {
            make("typical", { "sequence.trim_cut": { ok: false, error: "locked", delayMs: 100 } })
            card.nudge(2); card.commit(); card.nudge(1); card.commit()
            tryVerify(function () { return card.errorText.length > 0 }, 2000)
            compare(card.dOut, 0); compare(card.trimQueue.length, 0)
            verify(card.errorText.indexOf("these changes") > 0)
        }
        function test_9_missing_tools_make_the_card_read_only() {
            make("typical", { "sequence.cut_info": { ok: false, error: "unknown tool 'sequence.cut_info'", delayMs: 20 } })
            tryVerify(function () { return card.toolsMissing }, 2000)
            verify(!card.canTrim)
            chat.callLog = []
            card.nudge(3); card.commit()
            compare(card.dOut, 0); compare(calls("sequence.trim_cut").length, 0)
            verify(card.notice.indexOf("not available") >= 0)
        }
        function test_6_tool_frames_latest_wins() {
            var f = fixture("loading"); f.messages[0].payload.loading = false
            chat.loadFixture(f); chat.fixture.toolResponses["monitor.render_frame"] = { ok: true, result: { url: "" }, delayMs: 120 }
            chat.callLog = []
            card = createTemporaryObject(cardComponent, root, { cardId: "k1", kind: "trim", payload: f.messages[0].payload, ui: {} })
            waitForRendering(card)                            // frames are requested once laid out (never at width 0)
            for (var i = 0; i < 20; ++i) card.nudge(1)       // 20 frame changes while requests are in flight
            var r = calls("monitor.render_frame")
            verify(r.length <= 2, "one request per side in flight, got " + r.length)
            tryVerify(function () { return calls("monitor.render_frame").length >= 4 }, 2000, "render calls: " + JSON.stringify(calls("monitor.render_frame").map(function (c) { return c.args })))
            var last = calls("monitor.render_frame")
            console.log("PERF frames: 20 changes -> " + last.length + " render requests")
        }
    }
}
