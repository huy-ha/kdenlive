/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import ".."

// Push button. variant: "default" (grey), "primary" (accent: one per card, the action that moves on),
// "quiet" (no fill until hover: secondary actions in title bars and rows), "destructive" (red text: Discard).
// States: rest, hover, pressed, focus (Tab; Space or Return clicks), disabled (enabled: false), busy (spinner, ignores
// clicks), checked (checkable: true). Optional icon (Icons.js name) before the text, tooltip and shortcut hint.
FocusScope {
    id: b
    // VoiceOver: a button named by its text (or tooltip, for icon-only buttons); press = click
    Accessible.role: Accessible.Button
    Accessible.name: b.text.length ? b.text : (b.tooltip.length ? b.tooltip : b.icon)
    Accessible.description: b.text.length && b.tooltip.length ? b.tooltip : ""
    Accessible.focusable: true
    Accessible.checkable: b.checkable
    Accessible.checked: b.checked
    Accessible.onPressAction: b.activate()
    property string text: ""
    property string icon: ""
    property string variant: "default"
    property bool busy: false
    property bool checkable: false
    property bool checked: false
    property string tooltip: ""
    property string shortcut: ""
    property bool small: false
    property color iconColor: label.color
    // legacy (ChatButton): primary / destructive flags
    property bool primary: false
    property bool destructive: false
    readonly property string kind: primary ? "primary" : destructive ? "destructive" : variant
    // a disabled primary button is drawn neutral (dimmed grey), so it never reads as the action to take (verify-versions)
    readonly property bool accentFill: kind === "primary" && enabled
    property string demoState: ""          // gallery only: "hover" | "pressed" | "focus"
    readonly property bool hovered: mouse.containsMouse || demoState === "hover"
    readonly property bool pressed: mouse.pressed || keyPressed || demoState === "pressed"
    property bool keyPressed: false
    signal clicked()

    activeFocusOnTab: true
    implicitHeight: small ? Theme.controlHeightSmall : Theme.controlHeight
    implicitWidth: Math.max(implicitHeight, row.implicitWidth + 2 * (text.length ? Theme.space4 + Theme.space1 : Theme.space2))
    opacity: enabled ? 1 : Theme.disabledOpacity

    function activate() { if (!enabled || busy) return; if (checkable) checked = !checked; clicked() }

    Rectangle {
        id: bg
        anchors.fill: parent
        radius: height / 2          // [duet] pills; the ONE primary is the inverse pill (primaryFill)
        border.width: b.kind === "default" && !b.accentFill ? Theme.borderWidth : 0
        border.color: Theme.secondaryBorder
        color: b.accentFill ? (b.pressed ? Theme.controlPressed : b.hovered ? Theme.primaryHover : Theme.primaryFill)
             : b.pressed ? Theme.controlPressed
             : b.checked ? Theme.controlSelected
             : b.hovered ? Theme.controlHover
             : b.kind === "quiet" ? "transparent" : Theme.control
        Behavior on color { ColorAnimation { duration: Theme.durationFast; easing.type: Theme.easing } }
    }
    Row {
        id: row
        anchors.centerIn: parent
        spacing: Theme.space2
        opacity: b.busy ? 0 : 1
        Icon {
            visible: b.icon.length > 0
            name: b.icon
            anchors.verticalCenter: parent.verticalCenter
            color: b.iconColor
        }
        UiText {
            id: label
            visible: text.length > 0
            text: b.text
            role: "label"
            enabled: true
            font.weight: b.kind === "primary" ? Theme.fontWeightBold : Theme.fontWeightMedium
            color: b.accentFill ? (b.pressed ? Theme.textPrimary : Theme.primaryText) : b.kind === "destructive" ? Theme.danger : Theme.textPrimary
            anchors.verticalCenter: parent.verticalCenter
        }
    }
    Spinner { anchors.centerIn: parent; running: b.busy; color: label.color }
    FocusRing { target: bg; shown: b.activeFocus || b.demoState === "focus" }
    MouseArea {
        id: mouse
        anchors.fill: parent
        hoverEnabled: true
        enabled: b.enabled && !b.busy
        onClicked: b.activate()
    }
    Keys.onPressed: (e) => { if (e.key === Qt.Key_Space || e.key === Qt.Key_Return || e.key === Qt.Key_Enter) { keyPressed = true; e.accepted = true } }
    Keys.onReleased: (e) => { if (keyPressed && (e.key === Qt.Key_Space || e.key === Qt.Key_Return || e.key === Qt.Key_Enter)) { keyPressed = false; activate(); e.accepted = true } }
    Tooltip { text: b.tooltip; shortcut: b.shortcut; shown: mouse.containsMouse }
}
