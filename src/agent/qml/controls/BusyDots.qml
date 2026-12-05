/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import ".."

// Three pulsing dots: the agent is writing (in the conversation and the column header).
Row {
    id: dots
    Accessible.role: Accessible.Animation
    Accessible.name: "Working"
    property bool running: true
    property color color: Theme.agentMark
    property int dotSize: Theme.space2 + 1
    spacing: Theme.space1 + 1
    Repeater {
        model: 3
        Rectangle {
            width: dots.dotSize; height: dots.dotSize; radius: dots.dotSize / 2
            color: dots.color
            opacity: 0.25
            SequentialAnimation on opacity {
                running: dots.running && dots.visible && Qt.application.state === Qt.ApplicationActive   // perf-3
                loops: Animation.Infinite
                PauseAnimation { duration: index * Theme.durationFast }
                NumberAnimation { to: 1; duration: Theme.durationPulse / 2; easing.type: Theme.easing }
                NumberAnimation { to: 0.25; duration: Theme.durationPulse / 2; easing.type: Theme.easing }
                PauseAnimation { duration: (2 - index) * Theme.durationFast }
            }
        }
    }
}
