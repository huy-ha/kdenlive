/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import QtQuick.Layouts
import "../.."
import "../../controls"

// Mini scopes that follow the frame: a luma waveform and a vectorscope with the skin line, plus the skin readout.
// The traces are small images (waveform 192 x 96, vectorscope 128 x 128, transparent) rendered by the grade.scopes
// tool from the graded frame in a worker (scopes.py, numpy); this item only swaps Image sources, decoded
// asynchronously with retainWhileLoading so the old trace stays until the new one is ready. See ColorCard for how
// often they are requested (on release, and at most one request in flight while dragging).
//   waveform, vectorscope   trace URLs
//   skin                    {hue (degrees, BT.709 Cb/Cr), level (% Y'), faces} or null: no faces found
//   stale                   the traces lag the picture (a request is in flight): drawn dimmer
GridLayout {
    id: ms
    property url waveform
    property url vectorscope
    property var skin: null
    property bool stale: false
    property string error: ""            // the last scope request failed: said in the titles and the skin readout
    property bool live: true             // grade.scopes exists; false: the traces are the ones the card came with
    property bool stacked: true          // wide card: waveform over vectorscope; narrow: side by side
    property bool small: false           // beside the controls in a laptop-sized column: scopes at 3/4 size
    readonly property real scope: small ? Math.round(Theme.scopeSize * 0.75) : Theme.scopeSize
    readonly property bool hasSkin: skin !== null && skin !== undefined && skin.faces > 0 && skin.hue !== undefined
    readonly property real skinOffset: hasSkin ? vec.skinOffset(skin.hue) : 0
    columns: stacked ? 1 : 2
    rowSpacing: Theme.space3
    columnSpacing: Theme.space3

    Waveform {
        id: wf
        Layout.fillWidth: true
        Layout.preferredHeight: ms.scope * 3 / 4
        Layout.minimumWidth: ms.scope
        title: !ms.live ? "Luma · not live" : ms.error.length ? "Luma · unavailable" : ms.stale ? "Luma · catching up" : "Luma"
        Image {   // the trace (the control's own Image does not retain while loading; this one does)
            // left margin clears the graticule numbers so they never sit on the trace
            anchors.fill: parent; anchors.margins: Theme.space2; anchors.leftMargin: Theme.space2 + Theme.space6
            source: ms.waveform
            asynchronous: true; cache: false; retainWhileLoading: true
            fillMode: Image.Stretch; smooth: true
            opacity: ms.stale ? Theme.dimmedOpacity : 1
            Behavior on opacity { NumberAnimation { duration: Theme.durationFast } }
        }
    }
    RowLayout {
        spacing: Theme.space3
        Layout.fillWidth: !ms.small
        Vectorscope {
            id: vec
            Layout.preferredWidth: ms.scope
            Layout.preferredHeight: ms.scope
            skinHue: ms.hasSkin ? ms.skin.hue : NaN
            Image {
                anchors.fill: parent; anchors.margins: Theme.space2
                source: ms.vectorscope
                asynchronous: true; cache: false; retainWhileLoading: true
                fillMode: Image.PreserveAspectFit; smooth: true
                opacity: ms.stale ? Theme.dimmedOpacity : 1
            }
        }
        ColumnLayout {   // the skin readout (only when faces were found)
            visible: ms.stacked
            Layout.fillWidth: true
            Layout.alignment: Qt.AlignTop
            spacing: Theme.space1
            SkinReadout { error: ms.error; skin: ms.skin; offset: ms.skinOffset; shown: ms.hasSkin; Layout.fillWidth: true }
        }
    }
    SkinReadout {
        visible: !ms.stacked
        Layout.columnSpan: 2
        Layout.fillWidth: true
        error: ms.error
        skin: ms.skin; offset: ms.skinOffset; shown: ms.hasSkin
    }
}
