/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import QtQuick.Layouts
import org.kde.kdenlive.scrub 1.0
import ".."

// THE scrubbable picture of a take, for any card (README "Scrubbing"). One interface:
//   ScrubPlayer {
//       source: "/path/take.mp4"        // the camera original; its scrub proxy is found or made in the background
//       seconds: 12.5 / frame: 300      // the position (two-way); the strip, arrow keys and play move it
//       lut: someGradeLut               // the current look (GradedFrame's LUT shader): scrubbing shows the grade
//       marks: [{t, color}]  ranges: [{from, to, color}]   // on the strip
//       steadyFile: "<film>/steady/<key>.kdsteady.json"    // shown steadied (as the export renders it); steadied: false = as shot
//       Rectangle { ... }               // overlays: children are laid over the PICTURE (0,0 = its top-left corner,
//                                       // width / height = the picture's), drawn as geometry on top: they cost nothing
//   }
// Keys (when focused): Left / Right one frame, Shift+Left / Right one second, Space play / pause, Home / End.
// The proxy frame shows while moving; at rest the exact frame of the original replaces it (exact = true).
FocusScope {
    id: sp
    property string source: ""
    property alias frame: src.position
    property alias seconds: src.seconds
    property Item lut: null
    property real pixelAspect: 1.0
    property var steadyTrack: null
    property var holdTrack: null
    // [steadyrender] the take's steadying (the transform track the export renders): the picture is shown steadied
    // through the display shader (no extra decode); steadied: false shows it as shot
    property string steadyFile: ""
    property bool steadied: true
    readonly property bool showsSteadied: steadied && stabTrack.loaded
    readonly property real steadyCrop: stabTrack.cropUsed
    property var marks: []
    property var ranges: []
    property bool showStrip: true
    property bool keysEnabled: true
    property int stripHeight: 40
    property color matte: Theme.well
    default property alias overlays: overlayLayer.data
    readonly property alias engine: src
    readonly property alias playing: src.playing
    // [polish] sound: short grains at the pointer while scrubbing (off while dragging fast), the sound with the picture
    // when playing; the speaker on the picture turns it off and on (on by default)
    property alias sound: src.sound
    readonly property bool exact: src.exact
    readonly property bool scrubbing: strip.dragging
    readonly property string status: src.status
    readonly property real duration: src.duration
    readonly property real fps: src.fps
    // the picture's rectangle inside the player (for overlays placed from outside)
    readonly property rect pictureRect: Qt.rect(pic.x + frameItem.fxX, pic.y + frameItem.fxY, frameItem.fxW, frameItem.fxH)
    signal rested(int frame)
    implicitWidth: 480
    implicitHeight: 270 + (showStrip ? stripHeight + 6 : 0)
    activeFocusOnTab: true

    SteadyTrack { id: stabTrack; path: sp.steadyFile }

    ScrubSource {
        id: src
        source: sp.source
        // the exact frame at rest is decoded at the size shown (device pixels), never larger than the original
        exactWidth: Math.max(640, Math.ceil(frameItem.fxW * (Screen.devicePixelRatio || 1) / sp.pixelAspect))
        onRested: function (f) { sp.rested(f) }
    }

    Item {
        id: pic
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.top: parent.top
        height: parent.height - (sp.showStrip ? sp.stripHeight + 6 : 0)
        GradedFrame {
            id: frameItem
            anchors.fill: parent
            frameSource: src
            frameSize: Qt.size(src.frameWidth, src.frameHeight)
            lut: sp.lut
            pixelAspect: sp.pixelAspect
            matte: sp.matte
            steadyTrack: sp.steadyTrack
            holdTrack: sp.holdTrack
            steadyTime: src.seconds
            stab: sp.showsSteadied ? stabTrack.at(src.position) : null
            readonly property real fxW: frameAspect > 0 ? (width / height > frameAspect ? height * frameAspect : width) : width
            readonly property real fxH: frameAspect > 0 ? fxW / frameAspect : height
            readonly property real fxX: (width - fxW) / 2
            readonly property real fxY: (height - fxH) / 2
        }
        Item {
            id: overlayLayer
            objectName: "scrubOverlays"
            x: frameItem.fxX
            y: frameItem.fxY
            width: frameItem.fxW
            height: frameItem.fxH
        }
        IconButton {
            objectName: "scrubSound"
            anchors.right: parent.right
            anchors.top: parent.top
            anchors.margins: Theme.space2
            visible: src.hasSound && src.ready
            small: true
            icon: src.sound ? "speaker" : "mute"
            checked: src.sound
            tooltip: src.sound ? "Sound on while scrubbing and playing: click to turn it off" : "Sound off: click to hear the take while scrubbing and playing"
            Accessible.name: src.sound ? "Sound on" : "Sound off"
            onClicked: { src.sound = !src.sound; sp.forceActiveFocus() }
        }
        UiText {
            anchors.centerIn: parent
            visible: src.status === "making" && !src.ready
            text: "Preparing this take for scrubbing…"
            role: "meta"
            color: Theme.textOnPicture
        }
    }

    ScrubStrip {
        id: strip
        objectName: "scrubStrip"
        visible: sp.showStrip
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.bottom: parent.bottom
        height: sp.stripHeight
        source: sp.source
        duration: src.duration
        fps: src.fps > 0 ? src.fps : 24
        seconds: src.seconds
        marks: sp.marks
        ranges: sp.ranges
        onSeek: function (s) { sp.forceActiveFocus(); src.seconds = s }
    }

    // ---- test hook (tooltests/scrubspeed.py, cardtests): a scripted drag from `from` to `to` seconds in `ms` with an
    // ease in / out, the pointer moved on every 60 Hz tick; then rest. benchResult: frames shown per second during the
    // drag, the worst time the picture lagged the pointer, and the time to the exact frame after the pointer stopped.
    property var benchResult: null
    property var _bench: null
    function benchDrag(from, to, ms) {
        benchResult = null
        src.resetStats()
        _bench = { from: from, to: to, ms: ms, t0: Date.now(), ticks: 0 }
        benchTimer.start()
    }
    Timer {
        id: benchTimer
        interval: 16; repeat: true
        onTriggered: {
            var b = sp._bench
            var u = Math.min(1, (Date.now() - b.t0) / b.ms)
            var e = u * u * (3 - 2 * u)
            src.seconds = b.from + (b.to - b.from) * e
            b.ticks++
            if (u >= 1) {
                stop()
                var st = src.stats
                b.drag = { shownPerSecond: st.shown / (b.ms / 1000), worstStaleMs: st.worstStaleMs, shown: st.shown, ticks: b.ticks,
                           lastLatencyMs: st.lastLatencyMs }
                b.restAt = Date.now()
                benchRest.start()
            }
        }
    }
    Timer {
        id: benchRest
        interval: 10; repeat: true
        onTriggered: {
            var b = sp._bench
            if (src.exact || Date.now() - b.restAt > 3000) {
                stop()
                sp.benchResult = { shownPerSecond: b.drag.shownPerSecond, worstStaleMs: b.drag.worstStaleMs, shown: b.drag.shown,
                                   ticks: b.drag.ticks, restExactMs: src.exact ? Date.now() - b.restAt : -1, exact: src.exact,
                                   frames: src.frameCount }
            }
        }
    }

    Keys.enabled: keysEnabled
    Keys.onPressed: function (e) {
        var step = (e.modifiers & Qt.ShiftModifier) ? Math.round(src.fps || 24) : 1
        if (e.key === Qt.Key_Left) { src.step(-step); e.accepted = true }
        else if (e.key === Qt.Key_Right) { src.step(step); e.accepted = true }
        else if (e.key === Qt.Key_Space) { src.playing = !src.playing; e.accepted = true }
        else if (e.key === Qt.Key_Home) { src.position = 0; e.accepted = true }
        else if (e.key === Qt.Key_End) { src.position = src.frameCount - 1; e.accepted = true }
    }
}
