/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import ".."

// The scrub strip under a ScrubPlayer (README "Scrubbing"): small frames of the whole take (from its scrub proxy,
// image://scrub), the position, marks and shaded ranges; dragging anywhere on it moves the position at once.
//   marks   [{t (s), color?, label?}]   ticks above the frames
//   ranges  [{from, to, color?}]        shaded spans (for example where the steadying gives way)
Item {
    id: strip
    property string source: ""
    property real duration: 0          // s
    property real seconds: 0           // the position shown
    property real fps: 24
    property int tiles: Math.max(4, Math.min(24, Math.floor(width / 56)))
    property var marks: []
    property var ranges: []
    property bool dragging: mouse.pressed
    signal seek(real seconds)
    implicitHeight: 40
    Accessible.role: Accessible.Slider
    Accessible.name: "Position in the take"

    function _x(t) { return duration > 0 ? Math.max(0, Math.min(1, t / duration)) * width : 0 }

    Rectangle { anchors.fill: parent; color: Theme.well; radius: Theme.radiusSmall }
    Row {
        id: film
        anchors.fill: parent
        anchors.topMargin: 6
        clip: true
        Repeater {
            model: strip.source.length && strip.duration > 0 ? strip.tiles : 0
            Image {
                width: strip.width / strip.tiles
                height: film.height
                fillMode: Image.PreserveAspectCrop
                asynchronous: true
                cache: true
                sourceSize: Qt.size(160, 90)
                // the frame at the middle of the tile's span
                source: "image://scrub/" + Math.round((index + 0.5) / strip.tiles * strip.duration * strip.fps) + "/" + encodeURIComponent(strip.source)
                opacity: 0.85
            }
        }
    }
    Repeater {
        model: strip.ranges
        Rectangle {
            x: strip._x(modelData.from); width: Math.max(2, strip._x(modelData.to) - x)
            y: 6; height: strip.height - 6
            color: modelData.color || Qt.rgba(Theme.warn.r, Theme.warn.g, Theme.warn.b, 0.4)
        }
    }
    Repeater {
        model: strip.marks
        Rectangle {
            objectName: "scrubMark"
            x: strip._x(modelData.t) - 1; width: 2
            y: 0; height: 10
            color: modelData.color || Theme.accent
        }
    }
    Rectangle {
        objectName: "scrubHead"
        x: strip._x(strip.seconds) - 1
        width: 2; height: strip.height
        color: Theme.skimmer
    }
    MouseArea {
        id: mouse
        anchors.fill: parent
        preventStealing: true
        function go(mx) { if (strip.duration > 0) strip.seek(Math.max(0, Math.min(1, mx / width)) * strip.duration) }
        onPressed: function (m) { go(m.x) }
        onPositionChanged: function (m) { if (pressed) go(m.x) }
    }
}
