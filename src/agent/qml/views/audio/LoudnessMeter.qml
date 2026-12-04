/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import "../.."
import "../../controls"

// One clip's loudness on a LUFS scale (part of the audio card).
//   [well ......|measured|== gain ==|......target tick......]
// measured: the clip's integrated loudness as recorded (dim bar); level: after the gain (the brighter end of the bar);
// the gain between the two is drawn as a lighter segment (boost) or an outlined segment (cut). target: a tick across
// the meter. peakOver: the true peak after gain is above the limit (amber cap). Pure bindings: dragging the gain only
// moves two rectangles.
Item {
    id: m
    property real scaleMin: -50
    property real scaleMax: 0
    property real measured: NaN      // LUFS; NaN = not measured yet
    property real gain: 0            // dB
    property real target: -16
    property bool muted: false
    property bool peakOver: false
    property bool measuring: false
    readonly property real level: measured + gain
    readonly property bool known: !isNaN(measured)
    implicitHeight: Theme.space4
    implicitWidth: Theme.thumbWidth

    function fx(v) { return Math.max(0, Math.min(1, (v - scaleMin) / (scaleMax - scaleMin))) * width }

    Rectangle { anchors.fill: parent; radius: Theme.radiusSmall; color: Theme.well; border.width: Theme.borderWidth; border.color: Theme.hairline }
    // measured part (up to the lower of measured / level)
    Rectangle {
        visible: m.known && !m.muted
        x: Theme.borderWidth; y: Theme.borderWidth
        height: parent.height - 2 * Theme.borderWidth
        width: Math.max(0, m.fx(Math.min(m.measured, m.level)) - x)
        radius: Theme.radiusSmall - 1
        color: Theme.knobOff
    }
    // boost: lighter segment from measured to level
    Rectangle {
        visible: m.known && !m.muted && m.gain > 0
        x: m.fx(m.measured); y: Theme.borderWidth
        height: parent.height - 2 * Theme.borderWidth
        width: Math.max(0, m.fx(m.level) - x)
        color: Theme.knob
    }
    // cut: outlined segment from level to measured (what was taken away)
    Rectangle {
        visible: m.known && !m.muted && m.gain < 0
        x: m.fx(m.level); y: Theme.borderWidth
        height: parent.height - 2 * Theme.borderWidth
        width: Math.max(0, m.fx(m.measured) - x)
        color: "transparent"
        border.width: Theme.borderWidth; border.color: Theme.knobOff
    }
    // true peak above the limit: amber cap at the end of the bar
    Rectangle {
        visible: m.known && !m.muted && m.peakOver
        x: Math.max(0, m.fx(Math.max(m.level, m.measured)) - width); y: 0
        width: Theme.space1; height: parent.height
        color: Theme.warn
    }
    // target tick, taller than the meter
    Rectangle {
        x: Math.round(m.fx(m.target)); y: -Theme.space1
        width: Theme.borderWidth; height: parent.height + 2 * Theme.space1
        color: Theme.textPrimary
    }
    UiText {
        visible: m.muted      // "not measured" is said once, in the row's gain column
        anchors.left: parent.left; anchors.leftMargin: Theme.space2
        anchors.verticalCenter: parent.verticalCenter
        role: "meta"
        text: m.muted ? "Muted" : "Not measured"
    }
    // measuring: a dim sweep, no per-frame JS (one animation on x)
    Item {
        anchors.fill: parent
        clip: true
        visible: m.measuring && !m.known
        Rectangle {
            width: parent.width / 4; height: parent.height
            color: Theme.hairlineStrong
            NumberAnimation on x { from: -m.width / 4; to: m.width; duration: Theme.durationPulse * 2; loops: Animation.Infinite
                                   running: m.measuring && !m.known && m.visible; easing.type: Theme.easingAmbient }
        }
    }
}
