/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import QtQuick.Controls.Basic as B
import ".."

// A context / pop-up menu in the house style.
//   Menu { id: m; items: [{text: "Open in viewer", shortcut: "Space"}, {separator: true},
//                         {text: "Favourite", checked: true}, {text: "Reject", destructive: true}]
//          onTriggered: (index, item) => ... }
//   m.openAt(someItem)  (below it)  or  m.popup(x, y) (in the parent's coordinates)
// Keyboard: Up / Down move, Return chooses, Esc closes. Disabled items: enabled: false.
B.Popup {
    id: menu
    property var items: []
    property int currentIndex: -1
    signal triggered(int index, var item)
    padding: Theme.space2
    width: Theme.menuWidth
    modal: false
    focus: true
    closePolicy: B.Popup.CloseOnEscape | B.Popup.CloseOnPressOutside

    function popup(px, py) { x = px; y = py; currentIndex = -1; open() }
    function openAt(item) {
        var p = item.mapToItem(menu.parent, 0, item.height + Theme.space1)
        popup(p.x, p.y)
    }
    function usable(i) { var it = items[i]; return it && !it.separator && it.enabled !== false }
    function move(d) {
        var n = items.length
        for (var k = 1; k <= n; ++k) { var i = (currentIndex + d * k + n * 2) % n; if (usable(i)) { currentIndex = i; return } }
    }
    function choose(i) { if (!usable(i)) return; triggered(i, items[i]); close() }

    background: Rectangle { color: Theme.bar; radius: Theme.radiusLarge; border.color: Theme.hairlineStrong; border.width: Theme.borderWidth }
    enter: Transition { NumberAnimation { property: "opacity"; from: 0; to: 1; duration: Theme.durationFast; easing.type: Theme.easing } }
    contentItem: Column {
        focus: true
        Keys.onUpPressed: menu.move(-1)
        Keys.onDownPressed: menu.move(1)
        Keys.onReturnPressed: menu.choose(menu.currentIndex)
        Keys.onEnterPressed: menu.choose(menu.currentIndex)
        Repeater {
            model: menu.items
            Item {
                Accessible.role: modelData.separator ? Accessible.Separator : Accessible.MenuItem
                Accessible.name: modelData.text || ""
                Accessible.onPressAction: menu.choose(index)
                width: menu.availableWidth
                height: modelData.separator ? Theme.space4 + Theme.borderWidth : Theme.rowHeight
                readonly property bool usable: menu.usable(index)
                Rectangle { visible: !!modelData.separator; anchors.verticalCenter: parent.verticalCenter; x: Theme.space3
                            width: parent.width - 2 * Theme.space3; height: Theme.borderWidth; color: Theme.hairlineStrong }
                Rectangle { visible: !modelData.separator; anchors.fill: parent; radius: Theme.radiusSmall
                            color: index === menu.currentIndex && parent.usable ? Theme.accentSoft : "transparent" }
                Icon { visible: !!modelData.checked; name: "check"; size: Theme.iconSize - 3; x: Theme.space2; anchors.verticalCenter: parent.verticalCenter
                       color: Theme.textPrimary }
                UiText {
                    visible: !modelData.separator
                    x: Theme.space2 + Theme.iconSize + Theme.space1
                    anchors.verticalCenter: parent.verticalCenter
                    text: modelData.text || ""
                    color: !parent.usable ? Theme.textDisabled : modelData.destructive ? Theme.danger : Theme.textPrimary
                    enabled: true
                }
                UiText { visible: !modelData.separator && !!modelData.shortcut; anchors.right: parent.right; anchors.rightMargin: Theme.space3
                         anchors.verticalCenter: parent.verticalCenter; text: modelData.shortcut || ""; color: Theme.text3 }
                MouseArea { anchors.fill: parent; hoverEnabled: true; enabled: parent.usable
                            onEntered: menu.currentIndex = index; onClicked: menu.choose(index) }
            }
        }
    }
}
