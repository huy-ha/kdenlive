/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import QtQuick.Shapes
import ".."

// Hues sit where a BT.709 vectorscope shows them (red 103, yellow 167, green 241, cyan 283, blue 347, magenta 61
// degrees), so pushing the puck towards a colour moves the trace the same way on the scope.
// One three-way balance wheel (shadows, mid-tones or highlights): a muted hue ring, a puck for the colour balance
// (x, y in -1..1, inside the unit disc) and a level strip on the right (-1..1).
//   drag the puck (relative; Option = fine), drag the strip for the level, double-click either to reset,
//   arrow keys move the puck (Shift x10); the readout shows the hue angle and strength, or "neutral".
// edited() on every change, committed() at the end of a gesture that changed something (E): a click without movement,
// focus or a double-click on a neutral wheel write nothing. balanceMoved / levelMoved say which part the gesture changed
// (read them in the handlers; they reset after committed). levelTrue: the true level when it lies outside -1..1 (the
// strip shows it pinned to its end; a drag starts from the true value and stays between it and the range).
FocusScope {
    id: w
    Accessible.role: Accessible.Dial
    Accessible.name: w.label + " balance"
    Accessible.description: "arrow keys move the balance"
    Accessible.focusable: true
    property string label: "Shadows"
    property real bx: 0
    property real by: 0
    property real level: 0
    property real levelTrue: level
    property bool balanceMoved: false
    property bool levelMoved: false
    property real step: 0.01
    readonly property real strength: Math.hypot(bx, by)   // the true strength, also beyond the disc (shown above 100 %)
    readonly property int hueDegrees: Math.round((Math.atan2(by, bx) * 180 / Math.PI + 360) % 360)
    signal edited()
    signal committed()
    activeFocusOnTab: true
    // the keys a focused control handles are not taken by the editor's shortcuts (ChatController::eventFilter, E)
    readonly property bool takesKeys: true
    implicitWidth: Theme.wheelSize + Theme.space6
    implicitHeight: Theme.wheelSize + Theme.space1 + 2 * Theme.rowHeight
    opacity: enabled ? 1 : Theme.disabledOpacity
    readonly property real r: Theme.wheelSize / 2
    // a balance beyond the disc (the engine allows more than the wheel reaches) keeps its size until the artist brings it
    // in: the limit is the larger of the disc and where the gesture started (lim), never a collapse to the edge
    function setBalance(x, y, commit, lim) {
        var top = Math.max(1, lim !== undefined ? lim : Math.hypot(bx, by))
        var h = Math.hypot(x, y); if (h > top) { x *= top / h; y *= top / h }
        if (x !== bx || y !== by) { bx = x; by = y; balanceMoved = true; edited() }
        if (commit) finish()
    }
    function setLevel(v, commit, lo, hi) {
        v = Math.max(lo !== undefined ? lo : -1, Math.min(hi !== undefined ? hi : 1, v))
        if (v !== level) { level = v; levelTrue = v; levelMoved = true; edited() }
        if (commit) finish()
    }
    function finish() {
        burst.stop()
        if (balanceMoved || levelMoved) committed()
        balanceMoved = false; levelMoved = false
    }
    // a burst of arrow keys is one gesture: one commit after the idle
    Timer { id: burst; interval: Theme.burstIdleMs; onTriggered: w.finish() }
    onActiveFocusChanged: if (!activeFocus && burst.running) finish()
    Item {
        id: disc
        width: Theme.wheelSize; height: width
        Shape {
            anchors.fill: parent
            preferredRendererType: Shape.CurveRenderer
            ShapePath {
                strokeColor: "transparent"
                fillGradient: ConicalGradient {
                    centerX: w.r; centerY: w.r; angle: 0
                    GradientStop { position: 0 / 360; color: Qt.hsla(0.696, Theme.wheelSaturation, Theme.wheelLightness, 1) }
                    GradientStop { position: 61 / 360; color: Qt.hsla(0.833, Theme.wheelSaturation, Theme.wheelLightness, 1) }
                    GradientStop { position: 103 / 360; color: Qt.hsla(0.000, Theme.wheelSaturation, Theme.wheelLightness, 1) }
                    GradientStop { position: 167 / 360; color: Qt.hsla(0.167, Theme.wheelSaturation, Theme.wheelLightness, 1) }
                    GradientStop { position: 241 / 360; color: Qt.hsla(0.333, Theme.wheelSaturation, Theme.wheelLightness, 1) }
                    GradientStop { position: 283 / 360; color: Qt.hsla(0.500, Theme.wheelSaturation, Theme.wheelLightness, 1) }
                    GradientStop { position: 347 / 360; color: Qt.hsla(0.667, Theme.wheelSaturation, Theme.wheelLightness, 1) }
                    GradientStop { position: 360 / 360; color: Qt.hsla(0.696, Theme.wheelSaturation, Theme.wheelLightness, 1) }
                }
                PathAngleArc { centerX: w.r; centerY: w.r; radiusX: w.r; radiusY: w.r; startAngle: 0; sweepAngle: 360 }
            }
        }
        Rectangle { anchors.centerIn: parent; width: Theme.wheelSize - 2 * Theme.wheelRing; height: width; radius: width / 2; color: Theme.well }
        Rectangle { anchors.centerIn: parent; width: Theme.borderWidth; height: Theme.wheelSize - 2 * Theme.wheelRing; color: Theme.gridLine }
        Rectangle { anchors.centerIn: parent; height: Theme.borderWidth; width: Theme.wheelSize - 2 * Theme.wheelRing; color: Theme.gridLine }
        Rectangle {
            readonly property real reach: w.r - Theme.wheelRing - Theme.puckSize / 2
            width: Theme.puckSize; height: width; radius: width / 2
            readonly property real over: Math.max(1, Math.hypot(w.bx, w.by))   // beyond the disc: drawn pinned at its edge
            x: w.r + w.bx / over * reach - width / 2
            y: w.r - w.by / over * reach - height / 2
            color: "transparent"
            border.width: Theme.focusWidth
            border.color: pm.pressed ? Theme.knobActive : Theme.knob
            Rectangle { anchors.fill: parent; anchors.margins: -Theme.borderWidth; radius: width / 2; color: "transparent"
                        border.width: Theme.borderWidth; border.color: Theme.edge }
        }
        MouseArea {
            id: pm
            anchors.fill: parent
            preventStealing: true
            property real px; property real py; property real ox; property real oy
            onPressed: (m) => { w.forceActiveFocus(); px = m.x; py = m.y; ox = w.bx; oy = w.by }
            onPositionChanged: (m) => {
                var f = (m.modifiers & Qt.AltModifier) ? Theme.fineFactor : 1
                var reach = w.r - Theme.wheelRing
                w.setBalance(ox + (m.x - px) / reach * f, oy - (m.y - py) / reach * f, false, Math.hypot(ox, oy))
            }
            onReleased: w.finish()
            onDoubleClicked: w.setBalance(0, 0, true)
        }
        FocusRing { target: disc; shown: w.activeFocus; targetRadius: w.r }
    }
    Item {   // level strip
        id: strip
        x: Theme.wheelSize + Theme.space3
        width: Theme.space3; height: Theme.wheelSize
        Rectangle { anchors.horizontalCenter: parent.horizontalCenter; width: Theme.trackHeight + 1; height: parent.height; radius: width / 2
                    color: Theme.well; border.width: Theme.borderWidth; border.color: Theme.hairline }
        Rectangle { anchors.horizontalCenter: parent.horizontalCenter; y: parent.height / 2; width: parent.width; height: Theme.borderWidth; color: Theme.text3 }
        Rectangle {
            width: parent.width + Theme.space1; height: Theme.trackHeight + 1; radius: height / 2
            anchors.horizontalCenter: parent.horizontalCenter
            y: (1 - (w.level + 1) / 2) * (parent.height - height)
            color: lm.pressed ? Theme.knobActive : Theme.knob
        }
        MouseArea {
            id: lm
            anchors.fill: parent; anchors.margins: -Theme.space2
            preventStealing: true
            property real py; property real ol; property bool moved: false
            onPressed: (m) => { w.forceActiveFocus(); py = m.y; ol = w.levelTrue; moved = false }
            onPositionChanged: (m) => {
                if (!moved && Math.abs(m.y - py) < 1) return
                moved = true
                var f = (m.modifiers & Qt.AltModifier) ? Theme.fineFactor : 1
                w.setLevel(ol - (m.y - py) / strip.height * 2 * f, false, Math.min(-1, ol), Math.max(1, ol)) }
            onReleased: w.finish()
            onDoubleClicked: w.setLevel(0, true)
        }
    }
    UiText { y: Theme.wheelSize + Theme.space1; width: w.width; height: Theme.rowHeight; horizontalAlignment: Text.AlignHCenter
             text: w.label; color: w.activeFocus ? Theme.textPrimary : Theme.text2 }
    UiText { y: Theme.wheelSize + Theme.space1 + Theme.rowHeight; width: w.width; height: Theme.rowHeight; horizontalAlignment: Text.AlignHCenter
             elide: Text.ElideNone
             role: "value"; color: Theme.text3
             text: (w.strength < 0.005 ? "neutral" : w.hueDegrees + "° " + Math.round(w.strength * 100) + "%")
                   + (Math.abs(w.level) >= 0.005 ? " " + (w.level > 0 ? "+" : "") + w.level.toFixed(2) : "") }
    function stepBy(e, dx, dy) {
        var k = (e.modifiers & Qt.ShiftModifier) ? Theme.coarseFactor : (e.modifiers & Qt.AltModifier) ? Theme.fineFactor : 1
        setBalance(bx + dx * step * k, by + dy * step * k, false)
        burst.restart()
        e.accepted = true
    }
    Keys.onLeftPressed: (e) => stepBy(e, -1, 0)
    Keys.onRightPressed: (e) => stepBy(e, 1, 0)
    Keys.onUpPressed: (e) => stepBy(e, 0, 1)
    Keys.onDownPressed: (e) => stepBy(e, 0, -1)
}
