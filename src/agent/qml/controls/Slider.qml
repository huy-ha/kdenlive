/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import ".."

// The inspector parameter row:  [label] [track ..............] [number] [reset]
//   drag the knob or the track          Option (Alt) = fine (x0.1); Cmd-click on the track jumps there
//   drag the number to scrub it, click it to type, double-click it to reset (NumberField)
//   double-click the label or the track resets; the reset button shows only when value != defaultValue
//   keyboard: Left / Right one step, Shift x10, Option x0.1; Return types a value
//   bipolar (default): the fill grows from the default, with a tick there (exposure, temperature, gain)
//   gradient: "" | "temperature" | "tint" paints the track (white balance)
// edited(v) fires on every change (live preview); committed(v) at the end of a gesture (one undo step / tool call).
FocusScope {
    id: s
    // VoiceOver: "Temperature, slider, 5600 K"; increment / decrement move one step
    Accessible.role: Accessible.Slider
    Accessible.name: s.accessibleName
    property string accessibleName: s.label     // a slider without a visible label names what it changes (KA-3)
    Accessible.description: s.format ? s.format(s.value) : String(s.value)
    Accessible.focusable: true
    Accessible.onIncreaseAction: s.set(s.value + s.step, true)
    Accessible.onDecreaseAction: s.set(s.value - s.step, true)
    property string label: ""
    property real from: 0
    property real to: 1
    property real value: 0
    property real defaultValue: 0
    property real step: 0.01
    property int decimals: 2
    property string unit: ""
    property bool bipolar: true
    property string gradient: ""
    property int labelWidth: Theme.labelWidth
    property int fieldWidth: Theme.fieldWidth
    property bool showField: true
    property alias format: field.format
    property alias parse: field.parse
    property bool busy: false                         // the value is being applied (a bake, a call): shows on the field
    property string demoState: ""          // gallery only: "focus" | "drag" | "edit"
    readonly property bool dragging: drag.pressed || demoState === "drag"
    readonly property bool showsFocus: activeFocus || demoState === "focus" || demoState === "drag"
    readonly property bool changed: value !== defaultValue
    signal edited(real value)
    signal committed(real value)
    activeFocusOnTab: true
    // the keys a focused control handles are not taken by the editor's shortcuts (ChatController::eventFilter, E)
    readonly property bool takesKeys: true
    implicitHeight: Theme.rowHeight
    implicitWidth: labelWidth + Theme.thumbWidth + fieldWidth + Theme.iconSize + 3 * Theme.space2
    opacity: enabled ? 1 : Theme.disabledOpacity

    function frac(v) { return to === from ? 0 : (v - from) / (to - from) }
    function set(v, commit, start) { field.set(v, commit, start) }
    function reset() { field.reset() }

    UiText {
        id: lab
        width: s.label.length ? s.labelWidth : 0
        visible: s.label.length > 0
        height: parent.height
        text: s.label
        enabled: true
        horizontalAlignment: Text.AlignRight
        rightPadding: Theme.space4
        color: s.showsFocus ? Theme.textPrimary : Theme.text2
        MouseArea { anchors.fill: parent; onDoubleClicked: s.reset() }
    }
    Item {
        id: track
        anchors { left: lab.right; right: s.showField ? field.left : resetBtn.left; rightMargin: Theme.space4; verticalCenter: parent.verticalCenter }
        height: Theme.knobHeight
        Rectangle {
            id: groove
            anchors.verticalCenter: parent.verticalCenter
            width: parent.width; height: Theme.trackHeight; radius: height / 2
            color: Theme.track
            border.width: Theme.borderWidth; border.color: Theme.hairline
        }
        Rectangle {   // gradient track for white balance
            visible: s.gradient.length > 0
            anchors.fill: groove
            radius: groove.radius
            opacity: Theme.gradientOpacity * 2
            gradient: Gradient {
                orientation: Gradient.Horizontal
                GradientStop { position: 0; color: s.gradient === "tint" ? Theme.tintGreen : Theme.tempCold }
                GradientStop { position: 0.5; color: Theme.neutralMid }
                GradientStop { position: 1; color: s.gradient === "tint" ? Theme.tintMagenta : Theme.tempWarm }
            }
        }
        Rectangle {   // fill from the default (or from the left end)
            visible: s.gradient.length === 0
            anchors.verticalCenter: parent.verticalCenter
            height: Theme.trackHeight
            property real a: s.bipolar ? s.frac(s.defaultValue) : 0
            property real b: s.frac(s.value)
            x: Math.min(a, b) * track.width
            width: Math.abs(b - a) * track.width
            color: s.showsFocus ? Theme.accent : Theme.knobOff
        }
        Rectangle {   // default tick
            visible: s.bipolar
            x: s.frac(s.defaultValue) * track.width
            width: Theme.borderWidth; height: Theme.tickHeight
            anchors.verticalCenter: parent.verticalCenter
            color: Theme.text3
        }
        Rectangle {   // the knob: a narrow instrument tab
            id: knob
            width: Theme.knobWidth; height: Theme.knobHeight; radius: Theme.radiusSmall - 1
            x: Math.max(0, Math.min(1, s.frac(s.value))) * track.width - width / 2
            anchors.verticalCenter: parent.verticalCenter
            color: s.dragging ? Theme.knobActive : drag.containsMouse ? Theme.knobActive : Theme.knob
            border.width: Theme.borderWidth; border.color: Theme.edge
            Rectangle { anchors.centerIn: parent; width: Theme.borderWidth; height: parent.height / 2 - 1; color: Theme.knobOff }
        }
        MouseArea {
            id: drag
            anchors.fill: parent
            anchors.margins: -Theme.space1
            hoverEnabled: true
            preventStealing: true
            property real px
            property real pv
            property real p0
            property bool moved: false
            onPressed: (m) => {
                // the slider itself takes the keys: an open number editor closes (keeping only what was typed)
                field.endEdit(); field.focus = false
                s.forceActiveFocus()
                px = m.x
                pv = s.value
                p0 = s.value
                moved = false
                // a press never jumps the value (precise tool): Cmd-click jumps to the point, double-click resets
                if (m.modifiers & Qt.ControlModifier) { s.set(s.from + (m.x - Theme.space1) / track.width * (s.to - s.from), false); pv = s.value; p0 = pv; moved = true }
            }
            onPositionChanged: (m) => {
                if (!pressed) return
                // relative and incremental: Option (fine, x0.1) can be pressed or released mid-drag without a jump;
                // the whole range spans at least 300 px of travel, so a short drag is a small change
                var f = (m.modifiers & Qt.AltModifier) ? Theme.fineFactor : 1
                var span = Math.max(track.width, 300)
                if (!moved && Math.abs(m.x - px) < 1) return
                moved = true
                // a true value outside the range stays reachable: the drag is bounded by the range and its start (E)
                var lo = Math.min(s.from, s.to, p0), hi = Math.max(s.from, s.to, p0)
                pv = Math.max(lo, Math.min(hi, pv + (m.x - px) / span * (s.to - s.from) * f))
                px = m.x
                s.set(pv, false, p0)
            }
            // a click without movement writes nothing (E)
            onReleased: if (moved) s.committed(s.value)
            onDoubleClicked: s.reset()
        }
        FocusRing { target: groove; shown: (s.activeFocus && !field.editing) || s.demoState === "focus"; targetRadius: groove.radius }
    }
    NumberField {
        id: field
        visible: s.showField
        anchors { right: resetBtn.left; rightMargin: Theme.space1; verticalCenter: parent.verticalCenter }
        width: s.fieldWidth
        Binding on value { value: s.value }
        defaultValue: s.defaultValue
        from: s.from; to: s.to; step: s.step; decimals: s.decimals; unit: s.unit
        signed: s.bipolar
        demoState: s.demoState === "edit" ? "edit" : ""
        activeFocusOnTab: false
        onEdited: (v) => { s.value = v; s.edited(v) }
        onCommitted: (v) => s.committed(v)
        Spinner { anchors { left: parent.left; leftMargin: Theme.space2; verticalCenter: parent.verticalCenter }
                  running: s.busy; size: Theme.spinnerSize - 4 }
    }
    Item {
        id: resetBtn
        anchors { right: parent.right; verticalCenter: parent.verticalCenter }
        width: Theme.iconSize; height: Theme.iconSize
        opacity: s.changed ? 1 : 0
        Behavior on opacity { NumberAnimation { duration: Theme.durationFast } }
        Icon { anchors.centerIn: parent; name: "reset"; size: Theme.iconSize - 3; color: rm.containsMouse ? Theme.textPrimary : Theme.text3 }
        MouseArea { id: rm; anchors.fill: parent; hoverEnabled: true; enabled: s.changed; onClicked: s.reset() }
        Tooltip { text: "Reset to " + field.format(s.defaultValue); shown: rm.containsMouse && s.changed }
    }
    // a burst of key presses is one gesture and one commit (E)
    Keys.onLeftPressed: (e) => field.nudge(-step * ((e.modifiers & Qt.ShiftModifier) ? Theme.coarseFactor : (e.modifiers & Qt.AltModifier) ? Theme.fineFactor : 1))
    Keys.onRightPressed: (e) => field.nudge(step * ((e.modifiers & Qt.ShiftModifier) ? Theme.coarseFactor : (e.modifiers & Qt.AltModifier) ? Theme.fineFactor : 1))
    onActiveFocusChanged: if (!activeFocus) field.flushBurst()
    Keys.onReturnPressed: field.beginEdit()
}
