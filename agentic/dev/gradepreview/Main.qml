/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/

import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import org.kde.kdenlive.grade
import "qrc:/agent/qml/controls"

ApplicationWindow {
    id: win
    width: verifyMode ? 960 : 1440
    height: verifyMode ? 540 : 900
    visible: true
    color: "#161618"
    title: "Grade preview bench"

    // ---- options (rows) and sliders --------------------------------------------------------------------------------
    property var options: [
        { name: "Neutral", grade: {} },
        { name: "Warm", grade: { temp: 6, saturation: 1.05 } },
        { name: "Rich", grade: { contrast: 1.15, saturation: 1.12 } },
        { name: "Filmic soft (look)", grade: { look: { name: "filmic-soft", strength: 1.0 } } }
    ]
    readonly property int cols: 6
    property bool dragging: exposure.pressed || temperature.pressed || tint.pressed || contrast.pressed || saturation.pressed || bench.active

    function combined(o) {
        var g = {}
        for (var k in o) g[k] = o[k]
        if (g.version === undefined) g.version = 2   // a dict without version renders with v1 semantics
        g.exposure = (g.exposure || 0) + exposure.value
        g.temp = (g.temp || 0) + temperature.value
        g.tint = (g.tint || 0) + tint.value
        g.contrast = (g.contrast || 1) * contrast.value
        g.saturation = (g.saturation || 1) * saturation.value
        return g
    }
    function rebake() {
        if (verifyMode) return
        GradeService.focusGrade = (dragging && focusMode) ? "opt" + probeRow : ""   // --focus: only the dragged row while dragging
        var size = dragging ? draftSize : 33
        for (var i = 0; i < options.length; ++i)
            GradeService.setGrade("opt" + i, combined(options[i].grade), size)
    }
    onDraggingChanged: rebake() // release: final quality
    Component.onCompleted: {
        if (verifyMode) GradeService.setGrade("verify", verifyGrade, verifyLutSize)
        else rebake()
        GradeService.request("options", {}, function (ok, r) {
            if (ok) console.log("service options:", r.source, r.options.map(function (o) { return o.id }).join(","))
            else console.log("service options failed:", r)
        })
    }

    // ---- bench: sweep exposure once per displayed frame --------------------------------------------------------------
    FrameAnimation {
        running: bench.active
        onTriggered: exposure.value = 0.9 * Math.sin(elapsedTime * 2.0)
    }

    // ---- verification (one frame at 1:1, 16-bit readout) ------------------------------------------------------------
    property var verifyGrade: ({ version: 2, exposure: 0.4, temp: 5, contrast: 1.1, saturation: 1.15, shadows: 0.2 })
    property int verifyLutSize: 33
    property string verifySource: frameUrls.length > 2 ? frameUrls[2] : ""
    property bool verifyTetra: false
    property int verifyReadout: 0
    readonly property bool readoutReady: verifyMode && vlut.revision > 0 && vframe.ready

    GradeLut { id: vlut; gradeId: "verify" }

    GradedFrame {
        id: vframe
        visible: verifyMode
        x: 0; y: 0
        source: verifyMode ? verifySource : ""
        decodeAtShownSize: false
        width: status === Image.Ready ? sourceSizeNatural.width / Screen.devicePixelRatio : 100
        height: status === Image.Ready ? sourceSizeNatural.height / Screen.devicePixelRatio : 100
        property size sourceSizeNatural: Qt.size(960, 540)
        lut: vlut
        tetrahedral: verifyTetra
        readout: verifyReadout
    }

    // ---- the grid -------------------------------------------------------------------------------------------------
    ColumnLayout {
        visible: !verifyMode
        anchors.fill: parent
        anchors.margins: 16
        spacing: 12

        Repeater {
            model: win.options.length
            delegate: RowLayout {
                id: row
                required property int index
                spacing: 6
                Layout.fillWidth: true
                GradeLut { id: rowLut; gradeId: "opt" + row.index; objectName: "lut" + row.index }
                Label {
                    text: win.options[row.index].name
                    color: "#c8c8cc"
                    font.pixelSize: 12
                    Layout.preferredWidth: 70
                    elide: Text.ElideRight
                    wrapMode: Text.Wrap
                    maximumLineCount: 2
                    ToolTip.visible: hover.hovered && truncated
                    ToolTip.text: text
                    HoverHandler { id: hover }
                }
                Repeater {
                    model: win.cols
                    delegate: GradedFrame {
                        required property int index
                        Layout.preferredWidth: (win.width - 32 - 76 - 6 * (win.cols - 1)) / win.cols
                        Layout.preferredHeight: Layout.preferredWidth * 9 / 16
                        source: index < frameUrls.length ? frameUrls[index] : ""
                        lut: rowLut
                        wipe: wipeSlider.value
                        overlay: overlayBox.currentIndex
                        pixelAspect: cellPixelAspect
                        fillMode: cellFill
                    }
                }
            }
        }

        GridLayout {
            columns: 4
            columnSpacing: 12
            Layout.fillWidth: true
            Label { text: "Exposure"; color: "#c8c8cc" }
            Slider { id: exposure; from: -2; to: 2; value: 0; Layout.fillWidth: true; onValueChanged: win.rebake() }
            Label { text: "Temp"; color: "#c8c8cc" }
            Slider { id: temperature; from: -20; to: 20; value: 0; Layout.fillWidth: true; onValueChanged: win.rebake() }
            Label { text: "Tint"; color: "#c8c8cc" }
            Slider { id: tint; from: -20; to: 20; value: 0; Layout.fillWidth: true; onValueChanged: win.rebake() }
            Label { text: "Contrast"; color: "#c8c8cc" }
            Slider { id: contrast; from: 0.5; to: 1.8; value: 1; Layout.fillWidth: true; onValueChanged: win.rebake() }
            Label { text: "Saturation"; color: "#c8c8cc" }
            Slider { id: saturation; from: 0; to: 2; value: 1; Layout.fillWidth: true; onValueChanged: win.rebake() }
            Label { text: "Wipe"; color: "#c8c8cc" }
            Slider { id: wipeSlider; from: 0; to: 1; value: initialWipe; Layout.fillWidth: true }
            Label { text: "Overlay"; color: "#c8c8cc" }
            ComboBox { id: overlayBox; model: ["None", "Clipping", "False colour"]; currentIndex: initialOverlay }
            Label {
                Layout.columnSpan: 2
                color: "#8e8e93"
                text: GradeService.failed ? "service failed: " + GradeService.lastError
                      : GradeService.running ? "service running (restarts " + GradeService.restarts + ")" : "service starting…"
            }
        }
    }
}
