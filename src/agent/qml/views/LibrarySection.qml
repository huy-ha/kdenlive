/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import QtQuick.Layouts
import ".."
import "../controls"

// The library between header and conversation. Folded, it is one line (DESIGN.md 5.7):
//   > Library  48 clips · 5 shoots · 20 min · 3 need attention
// Unfolded, it hosts panels/LibraryPanel.qml (the browser, built by another team) at most maxFraction of the column.
// The fold state is remembered by the caller (expanded). Hidden while there is no library and no conversation.
Rectangle {
    id: sec
    objectName: "librarySection"
    property bool expanded: false
    property real maxHeight: 400
    property var summary: (typeof chat !== "undefined" && chat.library && chat.library.summary) ? chat.library.summary : null
    signal toggled(bool expanded)

    color: Theme.canvas
    clip: true
    implicitHeight: head.height + (expanded ? body.height : 0) + Theme.borderWidth
    Behavior on implicitHeight { enabled: Theme.motionScale > 0; NumberAnimation { duration: Theme.durationSlow; easing.type: Theme.easing } }

    function partsOf(s) {
        if (!s) return []
        var p = []
        if (s.clips !== undefined) p.push(s.clips + (s.clips === 1 ? " clip" : " clips"))
        if (s.shoots !== undefined) p.push(s.shoots + (s.shoots === 1 ? " shoot" : " shoots"))
        if (s.duration) p.push(String(s.duration))
        return p
    }
    readonly property int attention: summary && summary.attention ? summary.attention : 0

    FocusScope {
        id: head
        width: parent.width
        height: Theme.titleBarHeight
        activeFocusOnTab: true
        Keys.onSpacePressed: sec.flip()
        Keys.onReturnPressed: sec.flip()
        Row {
            id: headRow
            anchors.verticalCenter: parent.verticalCenter
            x: Theme.margin
            spacing: Theme.space3
            Icon {
                name: "chevron-right"; size: Theme.iconSize - 2; anchors.verticalCenter: parent.verticalCenter
                color: hm.containsMouse ? Theme.textPrimary : Theme.text2
                rotation: sec.expanded ? 90 : 0
                Behavior on rotation { NumberAnimation { duration: Theme.duration; easing.type: Theme.easing } }
            }
            UiText { text: "Library"; color: Theme.textPrimary; font.weight: Theme.fontWeightMedium; anchors.verticalCenter: parent.verticalCenter }
            UiText {
                role: "value"; color: Theme.text2; anchors.verticalCenter: parent.verticalCenter
                text: sec.partsOf(sec.summary).join("  ·  ")
                visible: text.length > 0
            }
            UiText {
                role: "value"; color: Theme.warn; anchors.verticalCenter: parent.verticalCenter
                visible: sec.attention > 0
                text: "·  " + sec.attention + " need" + (sec.attention === 1 ? "s" : "") + " attention"
            }
            UiText {
                visible: !sec.summary; color: Theme.text3; anchors.verticalCenter: parent.verticalCenter
                text: "Empty: drop footage to start"
            }
        }
        FocusRing { target: headRow; shown: head.activeFocus }
        MouseArea { id: hm; anchors.fill: parent; hoverEnabled: true; onClicked: { head.forceActiveFocus(); sec.flip() } }
    }
    function flip() { expanded = !expanded; toggled(expanded) }

    Loader {
        id: body
        y: head.height
        width: parent.width
        height: item ? Math.min(item.implicitHeight > 0 ? item.implicitHeight : sec.maxHeight, sec.maxHeight) : Theme.titleBarHeight
        active: sec.expanded
        asynchronous: true
        source: Qt.resolvedUrl("../panels/LibraryPanel.qml")
        onStatusChanged: if (status === Loader.Error) sourceComponent = missing
        opacity: sec.expanded ? 1 : 0
        Behavior on opacity { NumberAnimation { duration: Theme.durationFast } }
    }
    Component {
        id: missing
        Item {
            implicitHeight: Theme.titleBarHeight
            UiText { x: Theme.margin + Theme.iconSize + Theme.space3; anchors.verticalCenter: parent.verticalCenter
                     color: Theme.text3; text: "The library browser is not installed in this build." }
        }
    }
    Rectangle { anchors.bottom: parent.bottom; width: parent.width; height: Theme.borderWidth; color: Theme.hairline }
}
