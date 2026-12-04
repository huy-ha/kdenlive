/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import ".."

// A segmented control: one of a few mutually exclusive options (Shot / Scene / Option, Roll / Ripple, loudness targets,
// grid / list). model: list of strings, or of {text, icon, tooltip}. Keyboard: Tab focuses, Left / Right choose.
// The selected segment is a lighter grey (not the accent: it is a state, not an action).
FocusScope {
    id: seg
    Accessible.role: Accessible.PageTabList
    Accessible.focusable: true
    property var model: []
    property int currentIndex: 0
    property bool iconOnly: false
    property string demoState: ""
    signal activated(int index)
    activeFocusOnTab: true
    implicitHeight: Theme.controlHeight
    implicitWidth: segRow.implicitWidth + 2 * Theme.space1
    opacity: enabled ? 1 : Theme.disabledOpacity

    function itemText(m) { return typeof m === "string" ? m : (m.text || "") }
    function itemIcon(m) { return typeof m === "string" ? "" : (m.icon || "") }
    function choose(i) { if (i < 0 || i >= model.length || !enabled) return; if (i !== currentIndex) { currentIndex = i; activated(i) } }

    Rectangle { id: track; anchors.fill: parent; radius: Theme.radiusSmall; color: Theme.controlPressed
                border.color: Theme.hairlineStrong; border.width: Theme.borderWidth }
    Rectangle {   // the moving knob
        id: knob
        property Item cur: rep.count > seg.currentIndex && seg.currentIndex >= 0 ? rep.itemAt(seg.currentIndex) : null
        visible: cur !== null
        x: cur ? segRow.x + cur.x : 0
        width: cur ? cur.width : 0
        y: Theme.space1; height: parent.height - 2 * Theme.space1
        radius: Theme.radiusSmall - 1
        color: Theme.controlSelected
        Behavior on x { NumberAnimation { duration: Theme.duration; easing.type: Theme.easing } }
        Behavior on width { NumberAnimation { duration: Theme.duration; easing.type: Theme.easing } }
    }
    Row {
        id: segRow
        x: Theme.space1
        height: parent.height
        Repeater {
            id: rep
            model: seg.model
            Item {
                Accessible.role: Accessible.RadioButton
                Accessible.name: seg.itemText(modelData) || (typeof modelData === "string" ? "" : (modelData.tooltip || ""))
                Accessible.checkable: true
                Accessible.checked: index === seg.currentIndex
                Accessible.onPressAction: seg.choose(index)
                width: Math.max(seg.iconOnly ? Theme.controlHeight + Theme.space2 : 0, inner.implicitWidth + 2 * Theme.space4)
                height: segRow.height
                Row {
                    id: inner
                    anchors.centerIn: parent
                    spacing: Theme.space2
                    Icon { visible: name.length > 0; name: seg.itemIcon(modelData); anchors.verticalCenter: parent.verticalCenter
                           color: index === seg.currentIndex ? Theme.textPrimary : Theme.text2 }
                    UiText { visible: !seg.iconOnly; text: seg.itemText(modelData); enabled: true
                             color: index === seg.currentIndex ? Theme.textPrimary : mouse.containsMouse ? Theme.textPrimary : Theme.text2
                             anchors.verticalCenter: parent.verticalCenter }
                }
                MouseArea { id: mouse; anchors.fill: parent; hoverEnabled: true; onClicked: { seg.forceActiveFocus(); seg.choose(index) } }
                Tooltip { text: typeof modelData === "string" ? "" : (modelData.tooltip || ""); shown: mouse.containsMouse }
            }
        }
    }
    FocusRing { target: track; shown: seg.activeFocus || seg.demoState === "focus" }
    Keys.onLeftPressed: choose(currentIndex - 1)
    Keys.onRightPressed: choose(currentIndex + 1)
}
