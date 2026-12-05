/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import "../.."
import "../../controls"

// One clip in the grid: skimmable picture with factual badges on it, and the name (inline rename).
// All input goes through one MouseArea: hover skims, click selects and opens in the viewer (Cmd toggles, Shift extends),
// double-click opens, right-click / Control-click opens the context menu, dragging starts a drag the timeline accepts
// (ClipDrag). The tile owns no state: selection, current item and renaming live in the browser.
Item {
    id: tile
    // VoiceOver: "<caption>, 0:23, widescreen lens, selected"; press opens it in the viewer
    Accessible.role: Accessible.ListItem
    Accessible.name: (tile.clipData.name || "Shot") + (tile.clipData.durationText ? ", " + tile.clipData.durationText : "")
                     + (tile.clipData.anamorphic ? ", widescreen lens" : "") + (tile.clipData.attention ? ", worth a look" : "")
    Accessible.selected: tile.selected
    Accessible.selectable: true
    Accessible.onPressAction: tile.browser.openClip(tile.clipData)
    property var clipData: ({})
    required property string cid
    required property int index
    property var browser                       // LibraryBrowser
    property bool list: false
    readonly property bool selected: browser.selRev >= 0 && browser.isSelected(clipData.id)
    readonly property bool current: browser.currentIndex === index
    readonly property bool renaming: browser.renamingId === clipData.id && clipData.id !== undefined

    // skim only on real pointer moves, never while the view scrolls under a resting pointer (no sprite decodes on scroll)
    property real skimX: -1
    GridView.onReused: { skimX = -1; pic.reset() }
    GridView.onPooled: { skimX = -1; pic.reset() }

    ClipDrag { id: dragger; browser: tile.browser; clipData: tile.clipData; area: ma }

    SkimThumb {
        id: pic
        x: Theme.space2; y: Theme.space2
        width: parent.width - 2 * Theme.space2
        height: Math.round(width * 9 / 16)
        thumb: tile.clipData.thumb || ""
        strip: tile.clipData.strip || ""
        count: tile.clipData.stripCount || 0
        cols: tile.clipData.stripCols || 1
        rows: tile.clipData.stripRows || 1
        aspect: tile.clipData.aspect || 16 / 9
        duration: tile.clipData.duration || 0
        fps: tile.clipData.fps || 24
        hoverX: tile.browser.scrolling || ma.pressed || !ma.containsMouse ? -1 : tile.skimX
        skimAt: tile.current && tile.browser.keySkim >= 0 ? tile.browser.keySkim : -1
        selected: tile.selected
        current: tile.current
        focusShown: tile.browser.gridFocused
        // factual badges live on the picture (no text band under the grid): squeeze, and the log format when mixed
        badge: {
            var c = tile.clipData, p = []
            if (c.anamorphic) p.push(c.squeeze ? c.squeeze + "×" : "Widescreen lens")
            if (c.log && !tile.browser.lib.uniformLog) p.push(c.log)
            return p.join(" · ")
        }
        attentionText: tile.clipData.flags && tile.clipData.flags.length ? tile.browser.flagText(tile.clipData) : ""
        label: tile.clipData.durationText || ""
        attention: !!tile.clipData.attention
        pending: !!tile.clipData.pending
        rating: tile.clipData.rating || 0
    }
    // name row: rating mark, name or rename field
    Item {
        id: nameRow
        anchors { left: pic.left; right: pic.right; top: pic.bottom; topMargin: Theme.space2 }
        height: Theme.rowHeight - Theme.space2
        Rectangle {
            id: mark
            visible: (tile.clipData.rating || 0) !== 0
            width: Theme.space3; height: width; radius: width / 2
            anchors.verticalCenter: parent.verticalCenter
            color: (tile.clipData.rating || 0) > 0 ? Theme.ok : Theme.danger
        }
        UiText {
            visible: !tile.renaming
            anchors { left: mark.visible ? mark.right : parent.left; leftMargin: mark.visible ? Theme.space2 : 0; right: parent.right; verticalCenter: parent.verticalCenter }
            role: "label"
            color: tile.selected ? Theme.textPrimary : Theme.text2
            elide: Text.ElideMiddle
            text: tile.clipData.name || ""
        }
        Loader {
            anchors.fill: parent
            active: tile.renaming
            sourceComponent: RenameField { browser: tile.browser; clipData: tile.clipData }
        }
    }
    MouseArea {
        id: ma
        anchors.fill: parent
        hoverEnabled: true
        acceptedButtons: Qt.LeftButton | Qt.RightButton
        preventStealing: true          // a diagonal drag towards the timeline must not scroll the grid
        onPositionChanged: (m) => {
            if (pressed && dragger.moved(m)) return
            if (!tile.browser.scrolling) tile.skimX = m.x - pic.x
        }
        onExited: tile.skimX = -1
        onPressed: (m) => {
            tile.browser.takeFocus()
            if (m.button === Qt.RightButton || (m.modifiers & Qt.MetaModifier)) {
                if (!tile.selected) tile.browser.clickSelect(tile.index, 0)
                tile.browser.openMenu(tile, m.x, m.y)
                m.accepted = true
                return
            }
            dragger.pressed(m)
        }
        onClicked: (m) => {
            if (dragger.started) return
            if (m.button !== Qt.LeftButton || (m.modifiers & Qt.MetaModifier)) return
            tile.browser.clickSelect(tile.index, m.modifiers)
        }
        onDoubleClicked: (m) => { if (m.button === Qt.LeftButton) tile.browser.openClip(tile.clipData) }
    }
}
