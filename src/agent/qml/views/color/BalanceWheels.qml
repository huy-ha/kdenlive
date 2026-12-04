/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import QtQuick.Layouts
import "../.."
import "../../controls"

// Three-way balance (shadows / mid-tones / highlights) as three ColorWheels.
// The grade stores each zone as [temp, tint] steps (colorsci v2 'balance', -20..20). A wheel puts hues where the
// vectorscope shows them, so the puck position is converted: the warm direction of a temp step sits near 150° on a
// BT.709 Cb/Cr scope (towards orange / yellow) and a magenta tint step near 61°. The wheel's rim is `reach` steps.
// The level strip of each wheel is the zone's level: shadows -> 'shadows', mid-tones -> 'exposure' (stops),
// highlights -> 'highlights', so it moves together with those sliders. colorsci v2 has no gamma key, so the
// mid-tones strip IS exposure, and its label says so.
//   edited(patch) on every change, committed(patch) at the end of a gesture; patch is a partial grade
RowLayout {
    id: bw
    property var grade: ({})
    property real reach: 10
    signal edited(var patch)
    signal committed(var patch)
    spacing: Theme.space5

    readonly property real _aT: 150 * Math.PI / 180
    readonly property real _aM: 61 * Math.PI / 180
    readonly property real _det: Math.cos(_aT) * Math.sin(_aM) - Math.cos(_aM) * Math.sin(_aT)
    function toWheel(tt) {   // [temp, tint] -> {x, y} in the unit disc
        var t = tt ? tt[0] : 0, m = tt ? tt[1] : 0
        return { x: (t * Math.cos(_aT) + m * Math.cos(_aM)) / reach, y: (t * Math.sin(_aT) + m * Math.sin(_aM)) / reach }
    }
    function fromWheel(x, y) {
        x *= reach; y *= reach
        var t = (x * Math.sin(_aM) - y * Math.cos(_aM)) / _det
        var m = (Math.cos(_aT) * y - Math.sin(_aT) * x) / _det
        return [Math.round(t * 100) / 100, Math.round(m * 100) / 100]
    }
    function zone(z) { return grade && grade.balance && grade.balance[z] ? grade.balance[z] : [0, 0] }
    // only what the gesture changed (E): the balance for a puck gesture, the level for a strip gesture; a level is
    // written from the wheel's true value (never one clamped to the strip's range by being shown)
    function patchFor(z, w, scale) {
        var p = {}
        if (w.balanceMoved) {
            var b = { shadows: zone("shadows"), midtones: zone("midtones"), highlights: zone("highlights") }
            b[z] = fromWheel(w.bx, w.by)
            p.balance = b
        }
        if (w.levelMoved) {
            var v = Math.round(w.levelTrue * scale * 100) / 100
            if (z === "shadows") p.shadows = v
            else if (z === "highlights") p.highlights = v
            else p.exposure = v
        }
        return p
    }
    readonly property int changedCount: ["shadows", "midtones", "highlights"].filter(function (z) {
        var v = zone(z); return Math.abs(v[0]) > 0.005 || Math.abs(v[1]) > 0.005 }).length

    Repeater {
        model: [{ z: "shadows", label: "Shadows", level: "shadows", scale: 1.8 },
                { z: "midtones", label: "Mid · Exposure", level: "exposure", scale: 1 },
                { z: "highlights", label: "Highlights", level: "highlights", scale: 1.8 }]
        ColorWheel {
            id: wheel
            required property var modelData
            label: modelData.label
            readonly property var pos: bw.toWheel(bw.zone(modelData.z))
            Binding on bx { value: wheel.pos.x }
            Binding on by { value: wheel.pos.y }
            readonly property real trueLevel: (bw.grade[wheel.modelData.level] || 0) / wheel.modelData.scale
            Binding on level { value: Math.max(-1, Math.min(1, wheel.trueLevel)) }
            Binding on levelTrue { value: wheel.trueLevel }
            onEdited: bw.edited(bw.patchFor(modelData.z, wheel, modelData.scale))
            onCommitted: bw.committed(bw.patchFor(modelData.z, wheel, modelData.scale))
        }
    }
}
