/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import ".."

// An on/off switch (per-row enable in tables, settings). The accent fills it only when on.
// Optional text to the right; clicking the text toggles too. Space toggles when focused.
FocusScope {
    id: tg
    Accessible.role: Accessible.CheckBox
    Accessible.name: tg.text
    Accessible.checkable: true
    Accessible.checked: tg.checked
    Accessible.focusable: true
    Accessible.onPressAction: tg.flip()
    Accessible.onToggleAction: tg.flip()
    property bool checked: false
    property string text: ""
    property string demoState: ""
    signal toggled(bool checked)
    activeFocusOnTab: true
    implicitHeight: Math.max(Theme.toggleHeight, lbl.implicitHeight)
    implicitWidth: Theme.toggleWidth + (text.length ? Theme.space3 + lbl.implicitWidth : 0)
    opacity: enabled ? 1 : Theme.disabledOpacity
    function flip() { if (!enabled) return; checked = !checked; toggled(checked) }
    Rectangle {
        id: track
        width: Theme.toggleWidth; height: Theme.toggleHeight; radius: height / 2
        anchors.verticalCenter: parent.verticalCenter
        color: tg.checked ? (mouse.containsMouse ? Theme.accentHover : Theme.accent) : (mouse.containsMouse ? Theme.controlHover : Theme.control)
        border.width: tg.checked ? 0 : Theme.borderWidth
        border.color: Theme.hairlineStrong
        Behavior on color { ColorAnimation { duration: Theme.durationFast; easing.type: Theme.easing } }
        Rectangle {
            width: parent.height - 2 * Theme.space1; height: width; radius: width / 2
            y: Theme.space1
            x: tg.checked ? parent.width - width - Theme.space1 : Theme.space1
            color: mouse.pressed ? Theme.knobActive : Theme.knob
            Behavior on x { NumberAnimation { duration: Theme.duration; easing.type: Theme.easing } }
        }
    }
    UiText { id: lbl; x: Theme.toggleWidth + Theme.space3; anchors.verticalCenter: parent.verticalCenter; text: tg.text; visible: text.length > 0
             color: Theme.textPrimary; enabled: true }
    FocusRing { target: track; shown: tg.activeFocus || tg.demoState === "focus"; targetRadius: track.radius }
    MouseArea { id: mouse; anchors.fill: parent; hoverEnabled: true; onClicked: { tg.forceActiveFocus(); tg.flip() } }
    Keys.onSpacePressed: flip()
}
