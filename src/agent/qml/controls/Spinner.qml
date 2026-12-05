/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import ".."

// Indeterminate activity: 8 ticks that step (calmer than a smooth spin). Never blocks input.
Item {
    id: sp
    Accessible.role: Accessible.Animation
    Accessible.name: "Working"
    property bool running: true
    property real size: Theme.spinnerSize
    property color color: Theme.text2
    implicitWidth: size
    implicitHeight: size
    visible: running
    property int step: 0
    // still while the application is in the background: each step re-renders the whole chat widget (perf-3)
    Timer { interval: Theme.durationSpinnerStep; repeat: true; running: sp.running && sp.visible && Qt.application.state === Qt.ApplicationActive; onTriggered: sp.step = (sp.step + 1) % 8 }
    Repeater {
        model: 8
        Rectangle {
            width: Math.max(1.5, sp.size / 8); height: sp.size * 0.28; radius: width / 2
            x: sp.size / 2 - width / 2; y: 0
            color: sp.color
            opacity: 0.2 + 0.8 * (((index - sp.step + 8) % 8) / 7)
            transform: Rotation { origin.x: width / 2; origin.y: sp.size / 2; angle: index * 45 }
        }
    }
}
