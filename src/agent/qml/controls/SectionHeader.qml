/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import ".."

// A heading inside a card or panel: uppercase label with tracking, optional detail on the right and a hairline.
// Use it to separate groups in one card (Picture / White balance / Tone); do not use it as a card title.
Item {
    id: sh
    property string text: ""
    property string detail: ""
    property bool rule: true
    default property alias trailing: tail.data
    implicitHeight: Theme.rowHeight
    implicitWidth: lbl.implicitWidth + tail.implicitWidth + Theme.space4
    UiText {
        id: lbl
        anchors.verticalCenter: parent.verticalCenter
        text: sh.text.toUpperCase()
        font.letterSpacing: Theme.labelTracking
        font.weight: Theme.fontWeightMedium
        color: Theme.text3
    }
    UiText { anchors.left: lbl.right; anchors.leftMargin: Theme.space3; anchors.verticalCenter: parent.verticalCenter
             text: sh.detail; color: Theme.text3; visible: text.length > 0 }
    Row { id: tail; anchors.right: parent.right; anchors.verticalCenter: parent.verticalCenter; spacing: Theme.space2 }
    Rectangle { visible: sh.rule; anchors.bottom: parent.bottom; width: parent.width; height: Theme.borderWidth; color: Theme.hairline }
}
