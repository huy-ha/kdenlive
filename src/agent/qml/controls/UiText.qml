/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import ".."

// Text in the column's voice. role: "label" (11, secondary), "value" (11, primary, tabular figures), "meta" (10,
// tertiary), "title" (12 semibold), "body" (13, the conversation), "agent" (13, the agent's prose), "mono" (11 Menlo).
Text {
    id: t
    property string role: "label"
    readonly property bool numeric: role === "value" || role === "meta"
    color: role === "value" || role === "title" ? Theme.textPrimary
         : role === "agent" ? Theme.textAgent
         : role === "body" ? Theme.textPrimary
         : role === "meta" ? Theme.text3 : Theme.text2
    font.family: role === "mono" ? Theme.monoFamily : Theme.fontFamily
    font.pixelSize: role === "meta" ? Theme.fontSizeMeta
                  : role === "title" ? Theme.fontSizeCardTitle
                  : role === "body" || role === "agent" ? Theme.fontSizeBody
                  : role === "mono" ? Theme.fontSizeMono : Theme.fontSizeLabel
    font.weight: role === "title" ? Theme.fontWeightBold : Theme.fontWeightNormal
    font.features: numeric ? { "tnum": 1 } : ({})
    lineHeight: role === "body" || role === "agent" ? Theme.lineHeight : 1
    elide: role === "body" || role === "agent" ? Text.ElideNone : Text.ElideRight
    wrapMode: role === "body" || role === "agent" ? Text.Wrap : Text.NoWrap
    verticalAlignment: Text.AlignVCenter
    opacity: enabled ? 1 : Theme.disabledOpacity
    // VoiceOver reads every visible text (KA-1); set decorative: true for glyphs that only repeat what is said nearby
    property bool decorative: false
    Accessible.role: Accessible.StaticText
    Accessible.name: textFormat === Text.PlainText ? text : String(text).replace(/<[^>]*>/g, "")
    Accessible.ignored: decorative || !visible || !String(text).length
}
