/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import QtQuick.Layouts
import ".."

// A calm, centred empty state: large icon, a one-line headline, one or two sentences, optional actions and hints.
// Used for the first run ("Drop footage to begin"), an empty search, an empty bin. Sentence case, no exclamation marks.
Item {
    id: es
    property string icon: "drop"
    property string title: ""
    property string text: ""
    property var hints: []                 // short lines shown under the text, for example example requests
    property bool dropTarget: false        // draws a dashed-looking outline while files are dragged over
    default property alias actions: act.data
    implicitWidth: Theme.cardMaxWidth / 2
    implicitHeight: col.implicitHeight + 2 * Theme.space7
    Rectangle {
        anchors.fill: parent
        radius: Theme.radiusLarge
        color: es.dropTarget ? Theme.panelAlt : "transparent"
        border.width: es.dropTarget ? Theme.focusWidth : 0
        border.color: Theme.focusRing
        Behavior on color { ColorAnimation { duration: Theme.durationFast } }
    }
    ColumnLayout {
        id: col
        anchors.centerIn: parent
        width: Math.min(parent.width - 2 * Theme.space6, Theme.bubbleMaxWidth / 1.4)
        spacing: Theme.space4
        Icon { Layout.alignment: Qt.AlignHCenter; name: es.icon; size: Theme.iconSizeHuge; color: Theme.text3 }
        UiText { Layout.fillWidth: true; horizontalAlignment: Text.AlignHCenter; text: es.title; visible: text.length > 0
                 color: Theme.textPrimary; font.pixelSize: Theme.fontSizeLarge; font.weight: Theme.fontWeightBold }
        UiText { Layout.fillWidth: true; horizontalAlignment: Text.AlignHCenter; role: "agent"; color: Theme.text2; text: es.text
                 visible: text.length > 0 }
        Row { id: act; Layout.alignment: Qt.AlignHCenter; spacing: Theme.space4; visible: children.length > 0 }
        Repeater {
            model: es.hints
            UiText { Layout.fillWidth: true; horizontalAlignment: Text.AlignHCenter; color: Theme.text3; text: modelData }
        }
    }
}
