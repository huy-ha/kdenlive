/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import ".."

// [duet] Our presence mark (DESIGN.md D2): a round dark disc holding a small terracotta "slate" (a rounded square, the
// clapper's board) with one dark line across it. The line says what the assistant is doing:
//   resting   a straight line, still
//   thinking  the line breathes into a gentle wave
//   working   the line becomes a playhead that sweeps across the board
// The terracotta is the only saturated colour of the chat; it stays this small and away from the picture.
Item {
    id: mark
    property string mode: "resting"        // resting | thinking | working
    property int size: 28
    implicitWidth: size
    implicitHeight: size
    Accessible.role: Accessible.Indicator
    Accessible.name: mode === "working" ? "The assistant is working" : mode === "thinking" ? "The assistant is thinking" : "The assistant is resting"

    property real phase: 0
    NumberAnimation on phase {
        from: 0; to: 1
        duration: mark.mode === "working" ? 1400 : 2200
        loops: Animation.Infinite
        running: mark.mode !== "resting" && Theme.motionScale > 0 && mark.visible
    }
    onPhaseChanged: canvas.requestPaint()
    onModeChanged: canvas.requestPaint()

    Rectangle {
        anchors.fill: parent
        radius: width / 2
        color: Theme.presenceDisc
        border.width: Theme.borderWidth
        border.color: Theme.cardBorder
    }
    Canvas {
        id: canvas
        anchors.centerIn: parent
        width: Math.round(mark.size * 0.56)
        height: width
        antialiasing: true
        onPaint: {
            var c = getContext("2d")
            var w = width, h = height, r = w * 0.28
            c.reset()
            c.fillStyle = Theme.presence
            c.beginPath()
            c.moveTo(r, 0); c.lineTo(w - r, 0); c.quadraticCurveTo(w, 0, w, r)
            c.lineTo(w, h - r); c.quadraticCurveTo(w, h, w - r, h)
            c.lineTo(r, h); c.quadraticCurveTo(0, h, 0, h - r)
            c.lineTo(0, r); c.quadraticCurveTo(0, 0, r, 0)
            c.fill()
            c.strokeStyle = Theme.presenceLine
            c.lineWidth = Math.max(1.2, w * 0.09)
            c.lineCap = "round"
            c.beginPath()
            if (mark.mode === "working") {
                var x = w * (0.22 + 0.56 * (0.5 - 0.5 * Math.cos(mark.phase * 2 * Math.PI)))
                c.moveTo(x, h * 0.24); c.lineTo(x, h * 0.76)
            } else if (mark.mode === "thinking") {
                var a = h * 0.12 * Math.sin(mark.phase * 2 * Math.PI)
                c.moveTo(w * 0.22, h * 0.5)
                c.bezierCurveTo(w * 0.4, h * 0.5 - a, w * 0.6, h * 0.5 + a, w * 0.78, h * 0.5)
            } else {
                c.moveTo(w * 0.22, h * 0.5); c.lineTo(w * 0.78, h * 0.5)
            }
            c.stroke()
        }
    }
}
