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
    // negatives with a true minus (U+2212), as everywhere else in the cards (color-16); parse accepts both
    property var format: function (v) { return (signed && v > 0 ? "+" : "") + v.toFixed(decimals).replace("-", "−") + (unit.length ? " " + unit : "") }
    property var parse: function (t) { return parseFloat(String(t).replace(/−/g, "-").replace(/[^0-9eE+\-.,]/g, "").replace(",", ".")) }
    signal edited(real value)                // every change made by the user (drag, type, keys, reset)
    signal committed(real value)             // the end of a gesture: release, Return, reset (one undo step)
    activeFocusOnTab: true
    // the keys a focused control handles are not taken by the editor's shortcuts (ChatController::eventFilter, E)
    readonly property bool takesKeys: true
    implicitHeight: Theme.controlHeight - Theme.space1
    implicitWidth: Theme.fieldWidth
    opacity: enabled ? 1 : Theme.disabledOpacity

    // A true value outside [from, to] is shown as it is and never pulled into the range by a touch (README 2.9, E):
    // relative changes (drag, keys) may stay between the range and where they started.
    function clampRound(v, start) {
        var lo = from, hi = to
        if (start !== undefined && !isNaN(start)) { lo = Math.min(from, start); hi = Math.max(to, start) }
        v = Math.max(lo, Math.min(hi, v))
        var q = step * Theme.fineFactor
        return Math.round(v / q) * q
    }
    function set(v, commit, start) {
        if (isNaN(v)) return
        v = clampRound(v, start)
        if (v !== value) { value = v; edited(v) }
        if (commit) committed(value)
    }
    // the default exactly, not rounded to the fine step
    function reset() { if (value !== defaultValue) { value = defaultValue; edited(defaultValue) } committed(value) }
    // a burst of arrow keys is one gesture: the value follows each press, one commit when the keys stop (one undo step)
    function nudge(d) {
        if (!burst.running) burst.start0 = value
        set(value + d, false, burst.start0)
        burst.restart()
    }
    function flushBurst() { if (burst.running) { burst.stop(); committed(value) } }
    Timer { id: burst; interval: Theme.burstIdleMs; property real start0: 0; onTriggered: nf.committed(nf.value) }
    onActiveFocusChanged: if (!activeFocus) flushBurst()
    // the field opens with the number as shown (6790 for "6790 K", 98 for "98 %"), never the internal value: parse()
    // reads display units, so an edit of the pre-filled number stays in those units (KA-4)
    function editText(v) { return String(format(v)).replace(/[^0-9eE+\-−.,]+$/, "").replace(/^[^0-9+\-−.]+/, "").trim() }
    function beginEdit() { input.text = editText(value); input.startText = input.text; input.forceActiveFocus(); input.selectAll() }
    // leave edit mode (a press elsewhere in the control): commits only what the artist typed (E: a touch writes nothing)
    function endEdit() {
        if (!input.activeFocus) return
        if (input.text !== input.startText) set(parse(input.text), true)
        input.focus = false
    }
    // a value changed from outside while the editor is open but untouched: the editor shows it (A)
    onValueChanged: if (input.activeFocus && input.text === input.startText) { input.text = editText(value); input.startText = input.text; input.selectAll() }

    Rectangle {
        id: box
        anchors.fill: parent
        radius: Theme.radiusSmall
        color: Theme.field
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
        // Return commits and leaves edit mode; the key must not travel on to the field's own Return (which edits again)
        // (the FocusScope would hand focus straight back to this input if it kept its focus flag: drop it first)
        property string startText: ""
        function leave() { focus = false; nf.forceActiveFocus() }
        Keys.onReturnPressed: (e) => { e.accepted = true; nf.set(nf.parse(text), true); leave() }
        Keys.onEnterPressed: (e) => { e.accepted = true; nf.set(nf.parse(text), true); leave() }
        onEditingFinished: if (activeFocus && text !== startText) nf.set(nf.parse(text), true)
        Keys.onEscapePressed: leave()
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
            nf.set(pv + (m.x - px) / Theme.scrubPixelsPerStep * nf.step * f, false, pv)
        }
        onReleased: { if (moved) nf.committed(nf.value); else if (!dbl.running) dbl.start() }
        onDoubleClicked: { dbl.stop(); nf.reset() }
        Timer { id: dbl; interval: Qt.styleHints.mouseDoubleClickInterval; onTriggered: nf.beginEdit() }
    }
    FocusRing { target: box; shown: (nf.activeFocus && !input.activeFocus) || demoState === "focus" }
    Keys.onUpPressed: (e) => nudge(step * ((e.modifiers & Qt.ShiftModifier) ? Theme.coarseFactor : (e.modifiers & Qt.AltModifier) ? Theme.fineFactor : 1))
    Keys.onDownPressed: (e) => nudge(-step * ((e.modifiers & Qt.ShiftModifier) ? Theme.coarseFactor : (e.modifiers & Qt.AltModifier) ? Theme.fineFactor : 1))
    Keys.onReturnPressed: beginEdit()
}
