/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import QtQuick.Layouts
import "../.."
import "../../controls"

// The colour card's controls, in the order a colourist works: exposure; white balance (temperature in K, tint, the
// pad, pick a neutral); tone (contrast about a pivot, shadows, highlights); saturation; three-way balance behind a
// disclosure. Values are colorsci v2 grade keys. Each control is "controlled": it shows grade[key] and reports
//   edited(patch)            on every change (the card previews it: one property update + GradeService.setGrade)
//   committed(patch, label)  once at the end of a gesture (the card makes one undoable grade.set call)
// `base` holds the technical values every reset goes back to.
ColumnLayout {
    id: cc
    property var grade: ({})
    property var base: ({})
    property real baseKelvin: 5600
    property bool narrow: false
    // a narrow chat column: the pad beside its two sliders, small, and the three groups behind one segmented control
    // (Light: exposure and tone; White balance; Colour), so the picture and the controls fit a laptop list together
    property bool dense: false
    property int section: 0                  // dense: 0 light, 1 white balance, 2 colour
    signal sectionChosen(int section)
    function shows(i) { return !dense || section === i }
    property bool picking: false
    property bool pickBusy: false
    property bool pickAvailable: true        // grade.measure exists
    property bool wheelsOpen: false
    signal edited(var patch)
    signal committed(var patch, string label)
    signal pickRequested(bool on)
    signal wheelsToggled(bool open)
    spacing: Theme.space1

    function v(k, d) { return grade && grade[k] !== undefined ? grade[k] : (base && base[k] !== undefined ? base[k] : d) }
    function b(k, d) { return base && base[k] !== undefined ? base[k] : d }
    function one(k, x) { var p = {}; p[k] = x; return p }
    function signedStr(x, n) { return (x > 0 ? "+" : x < 0 ? "−" : "") + Math.abs(x).toFixed(n) }
    // temperature: colorsci v2 'temp' steps of 0.002 u'v' (about 3.9 mired), shown as kelvin around the base white;
    // a positive step is warmer, so it reads as a higher setting, as on a camera's white-balance dial
    readonly property real miredPerStep: 3.9
    function kelvin(t) { var m = 1e6 / baseKelvin - t * miredPerStep; return m > 0 ? 1e6 / m : 1e5 }
    // the readout stays sensible beyond the range a camera's white balance covers (the engine allows ±50 steps,
    // which in mireds passes infinity on the warm side): above 20000 K / below 2000 K it says so instead of a number
    function kelvinText(t) {
        var m = 1e6 / baseKelvin - t * miredPerStep
        if (m <= 50) return "above 20000 K"
        var k = 1e6 / m
        if (k < 2000) return "below 2000 K"
        return Math.round(k / 10) * 10 + " K"
    }
    function tempOf(k) { return (1e6 / baseKelvin - 1e6 / Math.max(1000, k)) / miredPerStep }
    readonly property int changedTone: ["contrast", "pivot", "shadows", "highlights"].filter(function (k) { var d = k === "contrast" ? 1 : k === "pivot" ? 0.18 : 0; return Math.abs(v(k, d) - b(k, d)) > 1e-6 }).length   // color-12

    Segmented {
        objectName: "colorSections"
        visible: cc.dense
        Layout.fillWidth: true
        Accessible.name: "Colour controls"
        model: [{ text: "Light", tooltip: "Exposure and tone" }, { text: "White balance", tooltip: "Temperature, tint, pick neutral" },
                { text: "Colour", tooltip: "Saturation and colour balance" }]
        currentIndex: cc.section
        onActivated: (i) => { cc.section = i; cc.sectionChosen(i) }
    }

    // ---------------------------------------------------------------- exposure
    SectionHeader { text: "Exposure"; Layout.fillWidth: true; visible: !cc.dense }
    Slider {
        visible: cc.shows(0)
        Layout.fillWidth: true
        label: "Exposure"; unit: "st"
        from: -4; to: 4; step: 0.05; decimals: 2
        defaultValue: cc.b("exposure", 0)
        Binding on value { value: cc.v("exposure", 0) }
        onEdited: (x) => cc.edited(cc.one("exposure", x))
        onCommitted: (x) => cc.committed(cc.one("exposure", x), "Exposure " + cc.signedStr(x, 2) + " stops")
    }

    // ---------------------------------------------------------------- white balance
    SectionHeader {
        visible: cc.shows(1)
        text: "White balance"; Layout.fillWidth: true; Layout.topMargin: cc.dense ? 0 : Theme.space3
        detail: Math.abs(cc.v("temp", 0)) < 0.05 && Math.abs(cc.v("tint", 0)) < 0.05 ? "" : cc.kelvinText(cc.v("temp", 0))
        Button {
            small: true; variant: "quiet"
            icon: "eyedropper"
            text: "Pick neutral"            // always labelled, also in a narrow column: an icon alone is hard to find
            // not checkable: its own toggle would break the binding to cc.picking (color-6); it shows the card's state
            checked: cc.picking
            busy: cc.pickBusy
            enabled: cc.pickAvailable
            tooltip: cc.pickAvailable ? "Pick neutral: click or drag over something that should be grey or white (Esc cancels)"
                                      : "Pick neutral needs the grade.measure tool, which this version of the editor does not have yet"
            onClicked: cc.pickRequested(!cc.picking)
        }
    }
    GridLayout {   // wide: sliders | pad; narrow: the pad under the sliders, never hidden
        visible: cc.shows(1)
        Layout.fillWidth: true
        columns: cc.dense || !(cc.narrow || cc.width < 520) ? 2 : 1
        columnSpacing: Theme.space5
        rowSpacing: Theme.space2
        ColumnLayout {
            Layout.fillWidth: true
            Layout.alignment: Qt.AlignVCenter
            spacing: Theme.space1
            Slider {
                id: tempSlider
                Layout.fillWidth: true
                label: "Temperature"
                gradient: "temperature"
                from: -40; to: 40; step: 0.5; decimals: 1
                defaultValue: cc.b("temp", 0)
                format: function (t) { return cc.kelvinText(t) }
                parse: function (s) { var k = parseFloat(String(s).replace(/[^0-9.]/g, "")); return isNaN(k) ? NaN : cc.tempOf(k) }
                Binding on value { value: cc.v("temp", 0) }
                onEdited: (x) => cc.edited(cc.one("temp", x))
                onCommitted: (x) => cc.committed(cc.one("temp", x), "Temperature " + cc.kelvinText(x))
            }
            Slider {
                Layout.fillWidth: true
                label: "Tint"
                gradient: "tint"
                from: -40; to: 40; step: 0.5; decimals: 1
                defaultValue: cc.b("tint", 0)
                Binding on value { value: cc.v("tint", 0) }
                onEdited: (x) => cc.edited(cc.one("tint", x))
                onCommitted: (x) => cc.committed(cc.one("tint", x), "Tint " + cc.signedStr(x, 1) + (x > 0 ? " (magenta)" : x < 0 ? " (green)" : ""))
            }
            UiText {
                visible: !cc.dense
                Layout.leftMargin: Theme.labelWidth
                role: "meta"
                text: cc.narrow ? "Relative to " + Math.round(cc.baseKelvin) + " K" : "Relative to " + Math.round(cc.baseKelvin) + " K · Option drags in fine steps"
                elide: Text.ElideRight
                Layout.fillWidth: true
            }
        }
        TempTintPad {   // the two sliders as one 2-D control; the pad's -1..1 spans ±20 steps
            id: pad
            Layout.alignment: cc.narrow && !cc.dense ? Qt.AlignHCenter : Qt.AlignVCenter
            Layout.preferredWidth: cc.dense ? Theme.padSize / 2 : Theme.padSize * 3 / 4
            Layout.preferredHeight: cc.dense ? Theme.padSize / 2 : Theme.padSize * 3 / 4
            readonly property real span: 20
            baseKelvin: cc.baseKelvin
            // the true value, also beyond the pad's span: the pad pins its puck at the edge and a drag starts from the true
            // value (clamping here made a 3 px drag cut 12000 K to 9500 K)
            Binding on temp { value: cc.v("temp", 0) / pad.span }
            Binding on tint { value: cc.v("tint", 0) / pad.span }
            function patch(t, n) { return { temp: Math.round(t * span * 10) / 10, tint: Math.round(n * span * 10) / 10 } }
            onEdited: (t, n) => cc.edited(patch(t, n))
            onCommitted: (t, n) => cc.committed(patch(t, n), "White balance " + cc.kelvinText(t * span) + ", tint " + cc.signedStr(n * span, 1))
        }
    }

    // ---------------------------------------------------------------- tone
    SectionHeader { text: "Tone"; Layout.fillWidth: true; Layout.topMargin: Theme.space3; visible: !cc.dense
                    detail: cc.changedTone > 0 ? cc.changedTone + " changed" : "" }
    Slider {
        visible: cc.shows(0)
        Layout.fillWidth: true
        label: "Contrast"
        from: 0.5; to: 2; step: 0.01; decimals: 2
        defaultValue: cc.b("contrast", 1)
        format: function (x) { return Math.round(x * 100) + " %" }
        parse: function (s) { return parseFloat(s) / 100 }
        Binding on value { value: cc.v("contrast", 1) }
        onEdited: (x) => cc.edited(cc.one("contrast", x))
        onCommitted: (x) => cc.committed(cc.one("contrast", x), "Contrast " + Math.round(x * 100) + " %")
    }
    Slider {
        visible: cc.shows(0)
        Layout.fillWidth: true
        label: "Pivot"
        bipolar: false
        from: 0.05; to: 0.6; step: 0.01; decimals: 2
        defaultValue: cc.b("pivot", 0.18)
        format: function (x) { return Math.round(x * 100) + " %" }
        parse: function (s) { return parseFloat(s) / 100 }
        Binding on value { value: cc.v("pivot", 0.18) }
        onEdited: (x) => cc.edited(cc.one("pivot", x))
        onCommitted: (x) => cc.committed(cc.one("pivot", x), "Contrast pivot " + Math.round(x * 100) + " % grey")
    }
    Slider {
        visible: cc.shows(0)
        Layout.fillWidth: true
        label: "Shadows"
        from: -1.8; to: 1.8; step: 0.02; decimals: 2
        defaultValue: cc.b("shadows", 0)
        Binding on value { value: cc.v("shadows", 0) }
        onEdited: (x) => cc.edited(cc.one("shadows", x))
        onCommitted: (x) => cc.committed(cc.one("shadows", x), "Shadows " + cc.signedStr(x, 2))
    }
    Slider {
        visible: cc.shows(0)
        Layout.fillWidth: true
        label: "Highlights"
        from: -1.8; to: 1.8; step: 0.02; decimals: 2
        defaultValue: cc.b("highlights", 0)
        Binding on value { value: cc.v("highlights", 0) }
        onEdited: (x) => cc.edited(cc.one("highlights", x))
        onCommitted: (x) => cc.committed(cc.one("highlights", x), "Highlights " + cc.signedStr(x, 2))
    }

    // ---------------------------------------------------------------- colour
    SectionHeader { text: "Colour"; Layout.fillWidth: true; Layout.topMargin: Theme.space3; visible: !cc.dense }
    Slider {
        visible: cc.shows(2)
        Layout.fillWidth: true
        label: "Saturation"
        bipolar: false
        from: 0; to: 2; step: 0.01; decimals: 2
        defaultValue: cc.b("saturation", 1)
        format: function (x) { return Math.round(x * 100) + " %" }
        parse: function (s) { return parseFloat(s) / 100 }
        Binding on value { value: cc.v("saturation", 1) }
        onEdited: (x) => cc.edited(cc.one("saturation", x))
        onCommitted: (x) => cc.committed(cc.one("saturation", x), "Saturation " + Math.round(x * 100) + " %")
    }
    RowLayout {
        visible: cc.shows(2)
        Layout.fillWidth: true
        Layout.topMargin: Theme.space2
        Disclosure {
            id: wheelsDisc
            Layout.fillWidth: true
            text: "Colour balance"
            detail: wheels.changedCount === 0 ? "neutral" : wheels.changedCount + " changed"
            expanded: cc.wheelsOpen
            onToggled: (e) => cc.wheelsToggled(e)
        }
        IconButton {   // reset the three zones' colour (the level strips are the Exposure / Shadows / Highlights rows)
            small: true; icon: "reset"
            opacity: wheels.changedCount > 0 ? 1 : 0
            enabled: wheels.changedCount > 0
            tooltip: "Reset colour balance to neutral"
            onClicked: cc.committed({ balance: cc.b("balance", { shadows: [0, 0], midtones: [0, 0], highlights: [0, 0] }) }, "Colour balance reset")
        }
    }
    Item {   // the wheels, behind the disclosure; height animates (DESIGN.md 10)
        visible: cc.shows(2)
        Layout.fillWidth: true
        Layout.preferredHeight: cc.wheelsOpen ? wheels.implicitHeight + Theme.space3 : 0
        clip: true
        Behavior on Layout.preferredHeight { NumberAnimation { duration: Theme.durationSlow; easing.type: Theme.easing } }
        BalanceWheels {
            id: wheels
            y: Theme.space3
            anchors.horizontalCenter: parent.horizontalCenter
            spacing: cc.narrow ? Theme.space3 : Theme.space6
            visible: parent.height > 0
            opacity: cc.wheelsOpen ? 1 : 0
            Behavior on opacity { NumberAnimation { duration: Theme.durationFast } }
            grade: cc.grade
            onEdited: (p) => cc.edited(p)
            onCommitted: (p) => cc.committed(p, "Colour balance")
        }
    }
}
