/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import ".."

// Thin progress bar. value 0..1; indeterminate: true runs a short sweep. Neutral grey fill (progress is not an action);
// tone "agent" uses agentMark while the agent works, "warn" / "danger" for a phase that has problems.
Item {
    id: pb
    Accessible.role: Accessible.ProgressBar
    Accessible.name: "Progress"
    Accessible.description: Math.round(pb.value * 100) + " %"
    property real value: 0
    property bool indeterminate: false
    property string tone: "neutral"
    implicitHeight: Theme.progressHeight
    implicitWidth: Theme.thumbWidth
    readonly property color fillColor: tone === "agent" ? Theme.agentMark : tone === "warn" ? Theme.warn : tone === "danger" ? Theme.danger : Theme.knob
    Rectangle { id: track; anchors.fill: parent; radius: height / 2; color: Theme.track; border.color: Theme.hairline; border.width: Theme.borderWidth; clip: true
        Rectangle {
            visible: !pb.indeterminate
            height: parent.height; radius: parent.radius
            width: Math.max(height, parent.width * Math.max(0, Math.min(1, pb.value)))
            color: pb.fillColor
            Behavior on width { NumberAnimation { duration: Theme.duration; easing.type: Theme.easing } }
        }
        Rectangle {
            id: sweep
            visible: pb.indeterminate
            height: parent.height; radius: parent.radius
            width: parent.width / 4
            color: pb.fillColor
            NumberAnimation on x { running: pb.indeterminate && pb.visible; loops: Animation.Infinite
                from: -sweep.width; to: track.width; duration: Theme.durationPulse * 2; easing.type: Theme.easingAmbient }
        }
    }
}
