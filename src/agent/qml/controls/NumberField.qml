/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import ".."

// A numeric value that is scrubbable, typeable and resettable (the number half of Slider; also alone: timecodes,
// gain in a table, kelvin).
//   drag horizontally on it   scrub (Theme.scrubPixelsPerStep px per step; Option = fine x0.1)
//   click without dragging    type a value; Return commits, Esc cancels, Tab commits and moves on
//   double-click              reset to defaultValue
//   Up / Down when focused    one step (Shift x10, Option x0.1)
// format(v) can be replaced for special displays (kelvin, timecode); parse(text) is its inverse.
FocusScope {
    id: nf
    Accessible.role: Accessible.SpinBox
    Accessible.name: nf.format(nf.value)
    Accessible.focusable: true
    Accessible.onIncreaseAction: nf.set(nf.value + nf.step, true)
    Accessible.onDecreaseAction: nf.set(nf.value - nf.step, true)
    property real value: 0
    property real defaultValue: 0
    property real from: -1e9
    property real to: 1e9
    property real step: 0.01
    property int decimals: 2
    property string unit: ""
    property bool signed: false              // show "+" for positive values (bipolar parameters)
    property string demoState: ""          // gallery only: "edit" | "focus"
    readonly property bool editing: input.activeFocus || demoState === "edit"
    readonly property bool scrubbing: scrub.pressed && scrub.moved
    property var format: function (v) { return (signed && v > 0 ? "+" : "") + v.toFixed(decimals) + (unit.length ? " " + unit : "") }
    property var parse: function (t) { return parseFloat(String(t).replace(/[^0-9eE+\-.,]/g, "").replace(",", ".")) }
    signal edited(real value)                // every change made by the user (drag, type, keys, reset)
    signal committed(real value)             // the end of a gesture: release, Return, reset (one undo step)
    activeFocusOnTab: true
    implicitHeight: Theme.controlHeight - Theme.space1
    implicitWidth: Theme.fieldWidth
    opacity: enabled ? 1 : Theme.disabledOpacity

    function clampRound(v) {
        v = Math.max(from, Math.min(to, v))
        var q = step * Theme.fineFactor
        return Math.round(v / q) * q
    }
    function set(v, commit) {
        if (isNaN(v)) return
        v = clampRound(v)
        if (v !== value) { value = v; edited(v) }
        if (commit) committed(value)
    }
    function reset() { set(defaultValue, true) }
    function beginEdit() { input.text = value.toFixed(decimals); input.forceActiveFocus(); input.selectAll() }

    Rectangle {
        id: box
        anchors.fill: parent
        radius: Theme.radiusSmall
        color: Theme.well
        border.width: Theme.borderWidth
        border.color: nf.editing ? Theme.accent : scrub.containsMouse || nf.scrubbing ? Theme.hairlineStrong : Theme.hairline
        Behavior on border.color { ColorAnimation { duration: Theme.durationFast } }
    }
    UiText {
        visible: !input.activeFocus
        anchors.fill: parent
        anchors.rightMargin: Theme.space2
        anchors.leftMargin: Theme.space2
        horizontalAlignment: Text.AlignRight
        role: "value"
        enabled: true
        text: nf.format(nf.value)
        color: nf.value === nf.defaultValue ? Theme.text2 : Theme.textPrimary
    }
    TextInput {
        id: input
        visible: activeFocus
        anchors.fill: parent
        anchors.rightMargin: Theme.space2
        anchors.leftMargin: Theme.space2
        horizontalAlignment: TextInput.AlignRight
        verticalAlignment: TextInput.AlignVCenter
        color: Theme.textPrimary
        selectionColor: Theme.accent
        selectedTextColor: Theme.textOnAccent
        font.family: Theme.fontFamily
        font.pixelSize: Theme.fontSizeLabel
        font.features: { "tnum": 1 }
        clip: true
        onAccepted: { nf.set(nf.parse(text), true); nf.forceActiveFocus() }
        onEditingFinished: if (activeFocus) nf.set(nf.parse(text), true)
        Keys.onEscapePressed: nf.forceActiveFocus()
    }
    MouseArea {
        id: scrub
        anchors.fill: parent
        hoverEnabled: true
        visible: !input.activeFocus
        cursorShape: Qt.SizeHorCursor
        preventStealing: true
        property real px
        property real pv
        property bool moved: false
        onPressed: (m) => { px = m.x; pv = nf.value; moved = false; nf.forceActiveFocus() }
        onPositionChanged: (m) => {
            if (!pressed) return
            if (Math.abs(m.x - px) > Theme.space1) moved = true
            if (!moved) return
            var f = (m.modifiers & Qt.AltModifier) ? Theme.fineFactor : 1
            nf.set(pv + (m.x - px) / Theme.scrubPixelsPerStep * nf.step * f, false)
        }
        onReleased: { if (moved) nf.committed(nf.value); else if (!dbl.running) dbl.start() }
        onDoubleClicked: { dbl.stop(); nf.reset() }
        Timer { id: dbl; interval: Qt.styleHints.mouseDoubleClickInterval; onTriggered: nf.beginEdit() }
    }
    FocusRing { target: box; shown: (nf.activeFocus && !input.activeFocus) || demoState === "focus" }
    Keys.onUpPressed: (e) => set(value + step * ((e.modifiers & Qt.ShiftModifier) ? Theme.coarseFactor : (e.modifiers & Qt.AltModifier) ? Theme.fineFactor : 1), true)
    Keys.onDownPressed: (e) => set(value - step * ((e.modifiers & Qt.ShiftModifier) ? Theme.coarseFactor : (e.modifiers & Qt.AltModifier) ? Theme.fineFactor : 1), true)
    Keys.onReturnPressed: beginEdit()
}
