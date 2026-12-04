/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import "../.."
import "../../controls"

// The LUFS scale above the meters of the audio card: tick labels every 10 LU and the target, aligned with
// LoudnessMeter (same scaleMin / scaleMax and width).
Item {
    id: r
    property real scaleMin: -50
    property real scaleMax: 0
    property real target: -16
    implicitHeight: Theme.rowHeight - Theme.space2
    function fx(v) { return Math.max(0, Math.min(1, (v - scaleMin) / (scaleMax - scaleMin))) * width }

    Repeater {
        model: {
            var a = []
            var step = r.width < Theme.thumbWidth * 1.5 ? 20 : 10       // fewer labels on a short scale
            for (var v = Math.ceil(r.scaleMin / step) * step; v <= r.scaleMax; v += step) a.push(v)
            return a
        }
        Item {
            x: r.fx(modelData); height: r.height
            // hide a scale label that would collide with the target label
            visible: Math.abs(r.fx(modelData) - r.fx(r.target)) > tl.implicitWidth / 2 + Theme.space7
            Rectangle { anchors.bottom: parent.bottom; width: Theme.borderWidth; height: Theme.space2; color: Theme.text3 }
            UiText {
                role: "meta"
                anchors.bottom: parent.bottom; anchors.bottomMargin: Theme.space2
                x: modelData === r.scaleMax ? -implicitWidth : modelData === r.scaleMin ? 0 : -implicitWidth / 2
                text: String(modelData).replace("-", "−")
            }
        }
    }
    Item {
        x: Math.round(r.fx(r.target)); height: r.height
        Rectangle { anchors.bottom: parent.bottom; width: Theme.borderWidth; height: Theme.space2 + Theme.space1; color: Theme.textPrimary }
        UiText {
            id: tl
            role: "label"
            color: Theme.textPrimary
            anchors.bottom: parent.bottom; anchors.bottomMargin: Theme.space2
            x: Math.max(-r.fx(r.target), Math.min(-implicitWidth / 2, r.width - r.fx(r.target) - implicitWidth))
            text: "Target " + String(r.target.toFixed(0)).replace("-", "−") + " LUFS"
            font.features: { "tnum": 1 }
        }
    }
}
