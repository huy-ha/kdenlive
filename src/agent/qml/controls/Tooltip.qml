/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import QtQuick.Controls.Basic as B
import ".."

// A hover tooltip in the house style: plain words, optional shortcut on the right.
//   Tooltip { text: "Merge into the sequence"; shortcut: "⌘↩"; shown: mouse.containsMouse }
// The delay is Theme.durationTooltip; it never takes focus or blocks the pointer.
B.ToolTip {
    id: tip
    property bool shown: false
    property string shortcut: ""
    visible: shown && text.length > 0
    delay: Theme.durationTooltip
    margins: Theme.space3              // kept inside the window: a control at the right edge does not cut its tooltip (audio-13)
    padding: Theme.space2 + 1
    leftPadding: Theme.space4
    rightPadding: Theme.space4
    contentItem: Row {
        spacing: Theme.space5
        UiText { role: "label"; color: Theme.textPrimary; text: tip.text; wrapMode: Text.Wrap; elide: Text.ElideNone
                 width: Math.min(implicitWidth, Theme.tooltipMaxWidth) }
        UiText { role: "label"; color: Theme.text3; text: tip.shortcut; visible: text.length > 0 }
    }
    background: Rectangle { color: Theme.bar; radius: Theme.radius; border.color: Theme.hairlineStrong; border.width: Theme.borderWidth }
    enter: Transition { NumberAnimation { property: "opacity"; from: 0; to: 1; duration: Theme.durationFast; easing.type: Theme.easing } }
    exit: Transition { NumberAnimation { property: "opacity"; from: 1; to: 0; duration: Theme.durationFast; easing.type: Theme.easing } }
}
