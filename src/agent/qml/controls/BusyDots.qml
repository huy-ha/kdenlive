/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import ".."

// Three pulsing dots: the agent (or a call) is working.
Row {
    id: dots
    property bool running: true
    property color color: Theme.agent
    property int dotSize: 5
    spacing: 3
    Repeater {
        model: 3
        Rectangle {
            width: dots.dotSize; height: dots.dotSize; radius: dots.dotSize / 2
            color: dots.color
            opacity: 0.25
            SequentialAnimation on opacity {
                running: dots.running && dots.visible
                loops: Animation.Infinite
                PauseAnimation { duration: index * Theme.durationFast }
                NumberAnimation { to: 1; duration: Theme.durationSlow; easing.type: Easing.InOutQuad }
                NumberAnimation { to: 0.25; duration: Theme.durationSlow; easing.type: Easing.InOutQuad }
                PauseAnimation { duration: (2 - index) * Theme.durationFast }
            }
        }
    }
}
