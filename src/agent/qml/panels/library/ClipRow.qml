/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import "../.."
import "../../controls"

// One clip in list mode:  [skimmable picture] name / scene · flags            badges   duration
// Same input model as ClipTile (one MouseArea: skim, click, Cmd/Shift, double-click, context menu, drag).
Rectangle {
    id: row
    Accessible.role: Accessible.ListItem
    Accessible.name: (row.clipData.name || "Shot") + (row.clipData.durationText ? ", " + row.clipData.durationText : "")
                     + (row.clipData.anamorphic ? ", widescreen lens" : "") + (row.clipData.attention ? ", worth a look" : "")
    Accessible.selected: row.selected
    Accessible.selectable: true
    Accessible.onPressAction: row.browser.openClip(row.clipData)
    // skim only on real pointer moves, never while the list scrolls under a resting pointer
    property real skimX: -1
    ListView.onReused: { skimX = -1; pic.reset() }
    ListView.onPooled: { skimX = -1; pic.reset() }
    property var clipData: ({})
    required property string cid
    required property int index
    property var browser
    readonly property bool selected: browser.selRev >= 0 && browser.isSelected(clipData.id)
    readonly property bool current: browser.currentIndex === index
    readonly property bool renaming: browser.renamingId === clipData.id && clipData.id !== undefined
    readonly property int picH: Math.max(Theme.rowHeight * 2 - Theme.space2, Math.round(browser.thumbSize * 9 / 16 * 0.5))
    height: picH + Theme.space3
    color: selected ? Theme.controlSelected : (index % 2 ? Theme.panelAlt : "transparent")

    ClipDrag { id: dragger; browser: row.browser; clipData: row.clipData; area: ma }

    SkimThumb {
        id: pic
        x: Theme.space3
        anchors.verticalCenter: parent.verticalCenter
        height: row.picH
        width: Math.round(height * 16 / 9)
        thumb: row.clipData.thumb || ""
        strip: row.clipData.strip || ""
        count: row.clipData.stripCount || 0
        cols: row.clipData.stripCols || 1
        rows: row.clipData.stripRows || 1
        aspect: row.clipData.aspect || 16 / 9
        duration: row.clipData.duration || 0
        fps: row.clipData.fps || 24
        hoverX: row.browser.scrolling || ma.pressed || !ma.containsMouse || row.skimX >= pic.width ? -1 : row.skimX
        skimAt: row.current && row.browser.keySkim >= 0 ? row.browser.keySkim : -1
        selected: false                       // the row shows selection
        attention: !!row.clipData.attention
        pending: !!row.clipData.pending
        rating: row.clipData.rating || 0
    }
    Column {
        anchors { left: pic.right; leftMargin: Theme.space4; right: trail.left; rightMargin: Theme.space4; verticalCenter: parent.verticalCenter }
        spacing: Theme.space1
        Item {
            width: parent.width; height: Theme.rowHeight - Theme.space2
            Rectangle {
                id: mark
                visible: (row.clipData.rating || 0) !== 0
                width: Theme.space3; height: width; radius: width / 2
                anchors.verticalCenter: parent.verticalCenter
                color: (row.clipData.rating || 0) > 0 ? Theme.ok : Theme.danger
            }
            UiText {
                visible: !row.renaming
                anchors { left: mark.visible ? mark.right : parent.left; leftMargin: mark.visible ? Theme.space2 : 0; right: parent.right; verticalCenter: parent.verticalCenter }
                role: "value"
                elide: Text.ElideMiddle
                text: row.clipData.name || ""
            }
            Loader { anchors.fill: parent; active: row.renaming; sourceComponent: RenameField { browser: row.browser; clipData: row.clipData } }
        }
        UiText {
            width: parent.width
            role: "meta"
            color: row.clipData.attention ? Theme.warn : Theme.text3
            text: {
                var c = row.clipData, p = []
                if (c.flags && c.flags.length) p.push(row.browser.flagText(c))
                var sc = row.browser.lib.sceneTitle[c.scene] || row.browser.lib.shootTitle[c.shoot] || ""
                if (sc) p.push(sc)
                return p.join(" · ")
            }
        }
    }
    Row {
        id: trail
        anchors { right: parent.right; rightMargin: Theme.space4; verticalCenter: parent.verticalCenter }
        spacing: Theme.space3
        Repeater {
            model: row.browser.narrow ? [] : row.browser.badgesOf(row.clipData)
            Rectangle {
                anchors.verticalCenter: parent.verticalCenter
                width: bt.implicitWidth + 2 * Theme.space2; height: bt.implicitHeight + Theme.space1
                radius: Theme.radiusSmall; color: "transparent"; border.width: Theme.borderWidth; border.color: Theme.hairlineStrong
                UiText { id: bt; anchors.centerIn: parent; role: "meta"; color: Theme.text2; text: modelData }
            }
        }
        UiText { anchors.verticalCenter: parent.verticalCenter; role: "value"; color: Theme.text2; text: row.clipData.durationText || ""
                 width: Theme.fieldWidth * 0.75; horizontalAlignment: Text.AlignRight }
    }
    Rectangle {   // keyboard focus ring on the current row
        anchors.fill: parent; anchors.margins: Theme.space1
        visible: row.current && row.browser.gridFocused && Theme.keyboardFocus
        radius: Theme.radiusSmall; color: "transparent"; border.width: Theme.focusWidth; border.color: Theme.focusRing
    }
    MouseArea {
        id: ma
        anchors.fill: parent
        hoverEnabled: true
        acceptedButtons: Qt.LeftButton | Qt.RightButton
        preventStealing: true          // a diagonal drag towards the timeline must not scroll the grid
        onPositionChanged: (m) => {
            if (pressed && dragger.moved(m)) return
            if (!row.browser.scrolling) row.skimX = m.x - pic.x
        }
        onExited: row.skimX = -1
        onPressed: (m) => {
            row.browser.takeFocus()
            if (m.button === Qt.RightButton || (m.modifiers & Qt.MetaModifier)) {
                if (!row.selected) row.browser.clickSelect(row.index, 0)
                row.browser.openMenu(row, m.x, m.y)
                return
            }
            dragger.pressed(m)
        }
        onClicked: (m) => { if (!dragger.started && m.button === Qt.LeftButton && !(m.modifiers & Qt.MetaModifier)) row.browser.clickSelect(row.index, m.modifiers) }
        onDoubleClicked: (m) => { if (m.button === Qt.LeftButton) row.browser.openClip(row.clipData) }
    }
}
