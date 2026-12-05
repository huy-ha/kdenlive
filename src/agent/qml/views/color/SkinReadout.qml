/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import QtQuick.Layouts
import "../.."
import "../../controls"

// The skin readout (DESIGN.md 9): a swatch, the word "Skin", the hue offset from the skin line and the level.
//   "+5° from the line, towards yellow" / "on the line" (|d| < 2) / "−4° from the line, towards red"
ColumnLayout {
    id: sr
    property var skin: null
    property real offset: 0
    property bool shown: false
    property string error: ""             // the measurement failed: say so, never "no faces"
    spacing: Theme.space1
    objectName: "skinReadout"
    // a readout, not a check box (color-13): VoiceOver reads it as one line, "Skin: No faces in this frame" (KA-10)
    Accessible.role: Accessible.StaticText
    Accessible.name: "Skin: " + readout.text
    RowLayout {
        spacing: Theme.space3
        Rectangle {   // the swatch only when there is a skin to show: an empty box reads as an unchecked check box (color-13)
            visible: sr.shown
            Layout.preferredWidth: Theme.iconSize; Layout.preferredHeight: Theme.iconSize
            radius: Theme.radiusSmall
            color: sr.shown && sr.skin.swatch ? sr.skin.swatch : Theme.well
            border.width: Theme.borderWidth; border.color: sr.shown ? Theme.skinLine : Theme.hairlineStrong
        }
        UiText { text: "Skin"; color: Theme.text2 }
        UiText {
            visible: sr.shown && sr.skin.faces > 1
            role: "meta"; text: sr.shown ? sr.skin.faces + " faces" : ""
        }
    }
    UiText {
        Layout.fillWidth: true
        id: readout
        role: "value"
        wrapMode: Text.WordWrap
        color: !sr.shown ? Theme.text3 : Math.abs(sr.offset) < 2 ? Theme.textPrimary : Math.abs(sr.offset) > 10 ? Theme.warn : Theme.textPrimary
        text: sr.error.length ? "Scopes unavailable"
             : !sr.shown ? (sr.skin && sr.skin.pending ? "Looking for faces…"
                            : sr.skin && sr.skin.faces === 0 && sr.skin.hue === undefined ? "No faces in this frame"
                            : sr.skin && sr.skin.faces === 0 ? "Face detection unavailable" : "Measuring…")
             : Math.abs(sr.offset) < 2 ? "On the line"
             : (sr.offset > 0 ? "+" : "−") + Math.abs(sr.offset).toFixed(0) + "° from the line, towards " + (sr.offset > 0 ? "yellow" : "red")
    }
    HoverHandler { id: errHover; enabled: sr.error.length > 0 }
    Tooltip { text: sr.error; shown: errHover.hovered && sr.error.length > 0 }
    UiText {
        visible: sr.shown && sr.skin.level !== undefined
        role: "value"; color: Theme.text2
        text: sr.shown && sr.skin.level !== undefined ? "Level " + Math.round(sr.skin.level) + " %" : ""
    }
}
