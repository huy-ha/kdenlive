/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import "../.."
import "../../controls"
import "LibraryData.js" as LD

// The organisation the agent made: All clips, documents (one per frame format) > shoots > scenes, then tag
// collections. A virtualised ListView over flattened rows; expansion is a map {nodeId: bool} owned by the browser
// (persisted by a card through saveUi). Keyboard: Up / Down move and choose, Left / Right fold and unfold.
ListView {
    id: tree
    readonly property bool takesKeys: true   // arrow keys navigate here, not the monitor (ChatController::eventFilter)
    property var lib
    property var expanded: ({})
    property string currentNode: "all"
    signal chosen(string nodeId)
    signal toggled(string nodeId, bool open)
    model: lib ? LD.flatten(lib, expanded) : []
    clip: true
    boundsBehavior: Flickable.StopAtBounds
    activeFocusOnTab: true
    keyNavigationEnabled: false
    currentIndex: {
        for (var i = 0; i < count; ++i) if (model[i] && model[i].id === currentNode) return i
        return 0
    }
    function step(d) {
        var i = currentIndex
        do { i += d } while (i >= 0 && i < count && model[i].kind === "header")
        if (i >= 0 && i < count) chosen(model[i].id)
    }
    Keys.onUpPressed: step(-1)
    Keys.onDownPressed: step(1)
    Keys.onLeftPressed: { var r = model[currentIndex]; if (r && r.hasChildren && r.open) toggled(r.id, false) }
    Keys.onRightPressed: { var r = model[currentIndex]; if (r && r.hasChildren && !r.open) toggled(r.id, true) }

    delegate: Item {
        id: d
        required property var modelData
        required property int index
        width: tree.width
        height: modelData.kind === "header" ? Theme.rowHeight + Theme.space2 : Theme.rowHeight
        readonly property bool isCurrent: tree.currentNode === modelData.id
        Rectangle {
            visible: d.modelData.kind !== "header"
            anchors { fill: parent; leftMargin: Theme.space2; rightMargin: Theme.space2 }
            radius: Theme.radiusSmall
            color: d.isCurrent ? (tree.activeFocus ? Theme.accentSoft : Theme.controlSelected) : rowMa.containsMouse ? Theme.panelAlt : "transparent"
        }
        UiText {   // section header
            visible: d.modelData.kind === "header"
            x: Theme.space4
            anchors.bottom: parent.bottom
            anchors.bottomMargin: Theme.space1
            role: "meta"
            font.capitalization: Font.AllUppercase
            font.letterSpacing: Theme.labelTracking
            text: d.modelData.title
        }
        Item {
            visible: d.modelData.kind !== "header"
            anchors.fill: parent
            Icon {   // disclosure
                id: disc
                x: Theme.space2 + d.modelData.depth * Theme.space5
                anchors.verticalCenter: parent.verticalCenter
                visible: d.modelData.hasChildren
                name: "chevron-right"
                size: Theme.iconSize - 4
                rotation: d.modelData.open ? 90 : 0
                color: Theme.text3
                Behavior on rotation { NumberAnimation { duration: Theme.duration; easing.type: Theme.easing } }
                MouseArea { anchors.fill: parent; anchors.margins: -Theme.space2; onClicked: tree.toggled(d.modelData.id, !d.modelData.open) }
            }
            Icon {
                id: ic
                x: disc.x + Theme.iconSize - 2
                anchors.verticalCenter: parent.verticalCenter
                name: LD.nodeIcon(d.modelData)
                size: Theme.iconSize - 2
                color: d.modelData.tag === "needs-attention" ? Theme.warn : d.isCurrent ? Theme.textPrimary : Theme.text2
            }
            UiText {
                anchors { left: ic.right; leftMargin: Theme.space2; right: cnt.left; rightMargin: Theme.space2; verticalCenter: parent.verticalCenter }
                text: d.modelData.title
                color: d.isCurrent ? Theme.textPrimary : Theme.text2
            }
            UiText {
                id: cnt
                anchors { right: parent.right; rightMargin: Theme.space4; verticalCenter: parent.verticalCenter }
                role: "meta"
                text: d.modelData.count
            }
            MouseArea {
                id: rowMa
                anchors { fill: parent; leftMargin: disc.x + disc.width }
                hoverEnabled: true
                onClicked: { tree.forceActiveFocus(); tree.chosen(d.modelData.id) }
                onDoubleClicked: if (d.modelData.hasChildren) tree.toggled(d.modelData.id, !d.modelData.open)
            }
        }
    }
}
