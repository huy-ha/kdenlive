/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import ".."

// White balance as one 2-D control: x = temperature (cool left, warm right), y = tint (magenta up, green down).
// temp and tint are normalised -1..1; kelvin() converts for display (baseKelvin + temp * kelvinRange).
//   drag the puck or anywhere (relative drag; Option = fine), double-click resets, arrow keys step (Shift x10)
// edited(temp, tint) on every change, committed(temp, tint) on release.
FocusScope {
    id: p
    Accessible.role: Accessible.Dial
    Accessible.name: "White balance pad: temperature across, tint up and down"
    Accessible.focusable: true
    property real temp: 0
    property real tint: 0
    property real baseKelvin: 5600
    property real kelvinRange: 2000
    property real step: 0.01
    readonly property bool dragging: ma.pressed
    property string demoState: ""
    signal edited(real temp, real tint)
    signal committed(real temp, real tint)
    activeFocusOnTab: true
    implicitWidth: Theme.padSize
    implicitHeight: Theme.padSize
    opacity: enabled ? 1 : Theme.disabledOpacity
    function kelvin() { return Math.round(baseKelvin + temp * kelvinRange) }
    function set(t, n, commit) {
        t = Math.max(-1, Math.min(1, t)); n = Math.max(-1, Math.min(1, n))
        if (t !== temp || n !== tint) { temp = t; tint = n; edited(t, n) }
        if (commit) committed(temp, tint)
    }
    Rectangle {
        id: field
        anchors.fill: parent
        radius: Theme.radius
        color: Theme.well
        border.width: Theme.borderWidth
        border.color: p.activeFocus ? Theme.hairlineStrong : Theme.hairline
        clip: true
        Rectangle { anchors.fill: parent; anchors.margins: Theme.borderWidth; radius: parent.radius; opacity: Theme.gradientOpacity
            gradient: Gradient { orientation: Gradient.Horizontal
                GradientStop { position: 0; color: Theme.tempCold } GradientStop { position: 0.5; color: Theme.neutralMid } GradientStop { position: 1; color: Theme.tempWarm } } }
        Rectangle { anchors.fill: parent; anchors.margins: Theme.borderWidth; radius: parent.radius; opacity: Theme.gradientOpacity
            gradient: Gradient {
                GradientStop { position: 0; color: Theme.tintMagenta } GradientStop { position: 0.5; color: "transparent" } GradientStop { position: 1; color: Theme.tintGreen } } }
        Rectangle { x: parent.width / 2; width: Theme.borderWidth; height: parent.height; color: Theme.gridLine }
        Rectangle { y: parent.height / 2; height: Theme.borderWidth; width: parent.width; color: Theme.gridLine }
    }
    UiText { role: "meta"; color: Theme.textOnPicture; x: Theme.space2; y: Theme.space1; text: "magenta" }
    UiText { role: "meta"; color: Theme.textOnPicture; x: Theme.space2; anchors.bottom: parent.bottom; anchors.bottomMargin: Theme.space1; text: "green" }
    UiText { role: "meta"; color: Theme.textOnPicture; anchors.right: parent.right; anchors.rightMargin: Theme.space2; anchors.bottom: parent.bottom
             anchors.bottomMargin: Theme.space1; text: "warm" }
    Rectangle {   // the puck: white ring with a dark outer ring, readable on any colour
        width: Theme.puckSize; height: width; radius: width / 2
        x: (p.temp + 1) / 2 * p.width - width / 2
        y: (1 - (p.tint + 1) / 2) * p.height - height / 2
        color: "transparent"
        border.width: Theme.focusWidth
        border.color: p.dragging ? Theme.knobActive : Theme.knob
        Rectangle { anchors.fill: parent; anchors.margins: -Theme.borderWidth; radius: width / 2; color: "transparent"
                    border.width: Theme.borderWidth; border.color: Theme.edge }
    }
    FocusRing { target: field; shown: p.activeFocus || p.demoState === "focus"; targetRadius: Theme.radius }
    MouseArea {
        id: ma
        anchors.fill: parent
        preventStealing: true
        property real px; property real py; property real pt; property real pn
        onPressed: (m) => { p.forceActiveFocus(); px = m.x; py = m.y; pt = p.temp; pn = p.tint }
        onPositionChanged: (m) => {
            var f = (m.modifiers & Qt.AltModifier) ? Theme.fineFactor : 1
            p.set(pt + (m.x - px) / p.width * 2 * f, pn - (m.y - py) / p.height * 2 * f, false)
        }
        onReleased: p.committed(p.temp, p.tint)
        onDoubleClicked: p.set(0, 0, true)
    }
    function stepBy(e, dx, dy) {
        var k = (e.modifiers & Qt.ShiftModifier) ? Theme.coarseFactor : (e.modifiers & Qt.AltModifier) ? Theme.fineFactor : 1
        set(temp + dx * step * k, tint + dy * step * k, true)
    }
    Keys.onLeftPressed: (e) => stepBy(e, -1, 0)
    Keys.onRightPressed: (e) => stepBy(e, 1, 0)
    Keys.onUpPressed: (e) => stepBy(e, 0, 1)
    Keys.onDownPressed: (e) => stepBy(e, 0, -1)
}
