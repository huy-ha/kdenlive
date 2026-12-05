/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import "../.."
import "../../controls"

// One clip of the audio card, two lines high:
//   [thumb] name  class · 0:12  ! reason        [waveform]   −23.4 → −16.0  [play] [mute]
//           [===== loudness meter on the LUFS scale, target tick =====]      [gain slider ...... +7.6 dB ↺]
// The row only shows and reports: gainEdited on every drag step (live meter), gainCommitted once per gesture
// (one tool call), muteToggled, playRequested. Keys while a control of the row has focus: M mute, P play.
FocusScope {
    id: row
    // ---- data
    property string name: ""
    property url thumb
    property url waveform
    property string meta: ""           // "speech · 0:12"
    property real measured: NaN        // LUFS
    property real truePeak: NaN        // dBTP as recorded
    property real gain: 0              // dB, current
    property real suggestion: 0        // dB, the agent's suggestion for the current target (double-click resets to it)
    property bool muted: false
    property string flag: ""           // reason the agent flagged the clip ("Clips at +0.4 dBTP"); "" = none
    property string error: ""          // the last call for this row failed / the clip could not be measured
    property bool measuring: false
    property bool busy: false          // a call for this row is in flight
    property bool interactive: true
    property bool gone: false          // the clip is no longer in the sequence: a record, nothing to play or set
    property bool narrow: false
    property bool alternate: false
    property string badge: ""          // e.g. "1.6×" for an anamorphic source
    // ---- scale
    property real scaleMin: -50
    property real scaleMax: 0
    property real target: -16
    property real peakLimit: -1
    // geometry shared with the card's ruler
    readonly property int thumbW: narrow ? Theme.thumbWidth / 4 + Theme.space4 : Theme.thumbWidth / 2 - Theme.space4
    // the gain column: a slider with its number when wide, only the scrubbable number (NumberField) when narrow
    readonly property int controlsW: narrow ? Theme.fieldWidth + Theme.iconSize + Theme.space1 : Theme.thumbWidth + Theme.space7 + Theme.space4
    readonly property real meterX: meter.x
    readonly property real meterW: meter.width

    signal gainEdited(real db)
    signal gainCommitted(real db)
    signal muteToggled(bool muted)
    signal playRequested()

    readonly property bool known: !isNaN(measured)
    readonly property bool peakOver: !isNaN(truePeak) && truePeak + gain > peakLimit + 0.05   // shown to 0.1 dB
    readonly property bool tooQuiet: known && measured < -50
    // why the gain cannot be set here, shown in place of the control
    readonly property string disabledReason: !known ? (measuring ? "Waiting for the measurement" : "Not measured: no gain to set")
                                             : muted ? "Muted (unmute to set the gain)" : ""
    // no audio to act on: not measured and not being measured (e.g. the clip has no audio stream)
    readonly property bool noAudio: !known && !measuring
    function fmt(v, d) { return (v > 0 ? "+" : "") + v.toFixed(d).replace("-", "−") }

    implicitHeight: 2 * Theme.rowHeight + Theme.space3
    Keys.onPressed: (e) => {
        if (!row.interactive || e.modifiers & (Qt.ControlModifier | Qt.MetaModifier)) return
        if (row.noAudio) return
        if (e.key === Qt.Key_M) { row.muteToggled(!row.muted); e.accepted = true }
        else if (e.key === Qt.Key_P) { row.playRequested(); e.accepted = true }
    }

    Rectangle { anchors.fill: parent; color: row.alternate ? Theme.panelAlt : Theme.panel }
    Rectangle {   // flagged / failed: a stripe at the left edge
        visible: row.flag.length > 0 || row.error.length > 0
        width: Theme.stripeWidth; height: parent.height
        color: row.error.length ? Theme.danger : Theme.warn
    }

    FrameImage {
        id: thumbImg
        x: Theme.space4
        width: row.thumbW
        height: Math.round(width * 9 / 16)
        anchors.verticalCenter: parent.verticalCenter
        source: row.thumb
        fill: false                    // letterbox wide (anamorphic) sources instead of cropping them
        badge: row.badge
        opacity: row.muted ? Theme.dimmedOpacity : 1
    }

    // ---- line 1: name, meta, flag
    Row {
        id: line1
        anchors { left: thumbImg.right; leftMargin: Theme.space4; right: wave.visible ? wave.left : topRight.left; rightMargin: Theme.space4 }
        y: Theme.space1
        height: Theme.rowHeight
        spacing: Theme.space3
        clip: true
        UiText { id: nameText; role: "value"; text: row.name; height: parent.height
                 width: Math.min(implicitWidth, parent.width * 0.5) }
        UiText { id: metaText; role: "label"; color: Theme.text3; height: parent.height; visible: !row.narrow || row.flag.length === 0 && row.error.length === 0
                 text: row.meta + (row.tooQuiet && row.flag.length === 0 ? (row.meta.length ? " · " : "") + "too quiet to normalise (below −50 LUFS)" : "")
                 // elided with its full text on hover (a crossfade names the other clip); leaves room for a flag
                 elide: Text.ElideRight; wrapMode: Text.NoWrap
                 width: Math.min(implicitWidth, Math.max(0, (line1.width - x) * (row.flag.length || row.error.length ? 0.5 : 1)))
                 Tooltip { text: metaText.text; shown: metaMouse.containsMouse && metaText.truncated }
                 MouseArea { id: metaMouse; anchors.fill: parent; hoverEnabled: true; acceptedButtons: Qt.NoButton } }
        Icon { visible: row.flag.length > 0 || row.error.length > 0; anchors.verticalCenter: parent.verticalCenter
               name: "warning"; size: Theme.iconSize - 3; color: row.error.length ? Theme.danger : Theme.warn }
        UiText { visible: row.flag.length > 0 || row.error.length > 0; height: parent.height
                 color: row.error.length ? Theme.danger : Theme.warn; text: row.error.length ? row.error : row.flag
                 width: Math.max(0, line1.width - x)
                 Tooltip { text: parent.text; shown: flagMouse.containsMouse && parent.truncated }
                 MouseArea { id: flagMouse; anchors.fill: parent; hoverEnabled: true; acceptedButtons: Qt.NoButton } }
    }
    // the small waveform, under the meter's right end when there is room
    Image {
        id: wave
        visible: !row.narrow && row.waveform.toString().length > 0
        anchors { right: topRight.left; rightMargin: Theme.space4 }
        y: Theme.space1 + Theme.space2
        width: Theme.thumbWidth / 2; height: Theme.rowHeight - 2 * Theme.space2
        source: row.waveform
        asynchronous: true
        fillMode: Image.Stretch
        sourceSize.width: width * Screen.devicePixelRatio
        sourceSize.height: height * Screen.devicePixelRatio
        opacity: row.muted ? Theme.disabledOpacity * 0.5 : 0.7
    }

    // ---- line 2: meter
    LoudnessMeter {
        id: meter
        anchors { left: thumbImg.right; leftMargin: Theme.space4; right: controls.left; rightMargin: Theme.space4 }
        y: Theme.rowHeight + Theme.space3 + (Theme.rowHeight - height) / 2
        scaleMin: row.scaleMin; scaleMax: row.scaleMax
        measured: row.measured; gain: row.gain; target: row.target
        muted: row.muted; peakOver: row.peakOver; measuring: row.measuring
    }

    // ---- top right: readout, play, mute
    Row {
        id: topRight
        anchors { right: parent.right; rightMargin: Theme.space2 }
        y: Theme.space1
        height: Theme.rowHeight
        spacing: Theme.space1
        UiText {     // the peak-over-limit state as a word, not colour alone
            visible: row.peakOver && !row.muted && row.known
            role: "meta"; height: parent.height; color: Theme.warn
            text: "PEAK " + row.fmt(row.truePeak + row.gain, 1); font.letterSpacing: Theme.labelTracking
            rightPadding: Theme.space2
        }
        UiText {
            role: "value"; height: parent.height
            rightPadding: Theme.space2
            color: row.muted ? Theme.text3 : Theme.text2
            text: !row.known ? (row.measuring ? "Measuring" : "\u2014")
                  : row.narrow || Math.abs(row.gain) < 0.05 ? row.fmt(row.measured + row.gain, 1)
                  : row.fmt(row.measured, 1) + " \u2192 " + row.fmt(row.measured + row.gain, 1)
            Tooltip { text: row.known ? "Measured " + row.fmt(row.measured, 1) + " LUFS" + (isNaN(row.truePeak) ? "" : ", true peak " + row.fmt(row.truePeak, 1) + " dBTP")
                              + "; after gain " + row.fmt(row.measured + row.gain, 1) + " LUFS" + (isNaN(row.truePeak) ? "" : ", " + row.fmt(row.truePeak + row.gain, 1) + " dBTP") : ""
                      shown: readoutMouse.containsMouse }
            MouseArea { id: readoutMouse; anchors.fill: parent; hoverEnabled: true; acceptedButtons: Qt.NoButton }
        }
        IconButton {
            icon: "play"; small: true
            anchors.verticalCenter: parent.verticalCenter
            enabled: !row.noAudio && !row.gone
            tooltip: "Play this clip in the viewer"; shortcut: "P"
            onClicked: row.playRequested()
        }
        IconButton {
            icon: row.muted ? "mute" : "speaker"; small: true
            anchors.verticalCenter: parent.verticalCenter
            checked: row.muted
            enabled: row.interactive && !row.noAudio && row.error.length === 0
            tooltip: row.muted ? "Unmute" : "Mute"; shortcut: "M"
            iconColor: row.muted ? Theme.warn : (hovered ? Theme.textPrimary : Theme.text2)
            onClicked: row.muteToggled(!row.muted)
        }
    }

    // ---- bottom right: gain
    Item {
        id: controls
        anchors { right: parent.right; rightMargin: Theme.space2 }
        y: Theme.rowHeight + Theme.space3
        height: Theme.rowHeight
        width: row.controlsW
        Slider {
            id: slider
            objectName: "gainSlider"
            accessibleName: "Gain, " + row.name
            visible: !row.narrow && row.interactive && row.disabledReason.length === 0
            anchors.fill: parent
            labelWidth: 0
            from: -24; to: 24; step: 0.1; decimals: 1; unit: "dB"     // the tools' range reaches +24 dB (audio-2)
            defaultValue: row.suggestion
            enabled: row.interactive && row.known && !row.muted
            busy: row.busy
            Binding on value { value: row.gain }
            onEdited: (v) => row.gainEdited(v)
            onCommitted: (v) => row.gainCommitted(v)
        }
        NumberField {     // narrow: the number alone (scrub, type, double-click = the agent's suggestion)
            id: field
            visible: row.narrow && row.interactive && row.disabledReason.length === 0
            anchors.verticalCenter: parent.verticalCenter
            width: Theme.fieldWidth
            from: -60; to: 24; step: 0.1; decimals: 1; unit: "dB"; signed: true
            defaultValue: row.suggestion
            enabled: row.interactive && row.known && !row.muted
            Binding on value { value: row.gain }
            onEdited: (v) => row.gainEdited(v)
            onCommitted: (v) => row.gainCommitted(v)
            Spinner { anchors { left: parent.left; leftMargin: Theme.space2; verticalCenter: parent.verticalCenter }
                      running: row.busy; size: Theme.spinnerSize - 4 }
        }
        // the agent's suggestion, explained on hover (the slider's tick / double-click)
        MouseArea {
            visible: slider.visible
            anchors.fill: parent
            hoverEnabled: true; acceptedButtons: Qt.NoButton
            Tooltip { text: "Suggested " + row.fmt(row.suggestion, 1) + " dB for the target (the tick); double-click to apply"
                      shown: parent.containsMouse }
        }
        UiText {     // read-only (card done): the gain as a plain value, not a dimmed control
            visible: !row.interactive && row.disabledReason.length === 0
            anchors.fill: parent
            role: "value"; color: Theme.text2
            verticalAlignment: Text.AlignVCenter
            horizontalAlignment: row.narrow ? Text.AlignLeft : Text.AlignRight
            rightPadding: Theme.space2
            text: "Gain " + row.fmt(row.gain, 1) + " dB"
        }
        UiText {     // the reason the gain cannot be set, in place of the control
            visible: row.disabledReason.length > 0
            anchors.fill: parent
            role: "label"; color: Theme.text3
            verticalAlignment: Text.AlignVCenter
            text: row.narrow && !row.known ? (row.measuring ? "Measuring" : "Not measured") : row.narrow && row.muted ? "Muted" : row.disabledReason
        }
        Item {
            visible: row.narrow && row.interactive && row.disabledReason.length === 0
            anchors { right: parent.right; verticalCenter: parent.verticalCenter }
            width: Theme.iconSize; height: Theme.iconSize
            opacity: Math.abs(row.gain - row.suggestion) > 0.05 && field.enabled ? 1 : 0
            Icon { anchors.centerIn: parent; name: "reset"; size: Theme.iconSize - 3; color: rm.containsMouse ? Theme.textPrimary : Theme.text3 }
            MouseArea { id: rm; anchors.fill: parent; hoverEnabled: true; enabled: parent.opacity > 0; onClicked: field.reset() }
            Tooltip { text: "Reset to the suggestion, " + row.fmt(row.suggestion, 1) + " dB"; shown: rm.containsMouse }
        }
    }
}
