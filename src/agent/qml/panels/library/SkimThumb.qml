/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import QtQuick.Window
import "../.."
import "../../controls"
import "LibraryData.js" as LD

// A library picture with Final-Cut-style skimming, driven from outside (the tile's one MouseArea sets hoverX), so the
// tile keeps a single pointer handler for click, drag, context menu and skim.
//   At rest:   the thumbnail (one small JPEG, decoded at the size shown).
//   Skimming:  the clip's pre-extracted sprite (N frames side by side, made at ingest). It is requested on the first
//              hover and kept, so scrolling never decodes a sprite; the pointer only moves the sprite's x (no decoding,
//              no JavaScript per frame beyond the bindings). Skim line in Theme.skimmer, timecode plate under it.
// Differs from controls/FilmStrip in three ways the library needs: lazy sprite, external pointer, rows > 1 sprites,
// letterboxing inside a fixed 16:9 cell (anamorphic clips keep their real shape).
Item {
    id: st
    property url thumb
    property url strip
    property int count: 0
    property int cols: 1
    property int rows: 1
    property real aspect: 16 / 9            // display aspect of the clip (de-squeezed)
    property real duration: 0
    property real fps: 24
    property real hoverX: -1                // pointer x in this item, or -1
    property real skimAt: -1                // keyboard skim (0..1), or -1
    property bool selected: false
    property bool current: false            // keyboard focus is on this clip
    property bool focusShown: false
    property string badge: ""
    property string label: ""               // bottom-left plate at rest (duration)
    property bool attention: false
    property string attentionText: ""       // the flags in words: tooltip of the attention mark (also in list view)
    property bool pending: false            // not analysed yet: placeholder
    property int rating: 0                  // -1 rejected (dimmed), 1 favourite
    readonly property real position: skimAt >= 0 ? skimAt : (hoverX >= 0 ? Math.max(0, Math.min(0.999, hoverX / width)) : -1)
    property bool _wantStrip: false
    onPositionChanged: if (position >= 0 && count > 0) _wantStrip = true
    onStripChanged: _wantStrip = false          // a recycled delegate showing another clip: no sprite until it is skimmed
    function reset() { _wantStrip = false }
    // decode sizes in buckets, so dragging the size slider does not re-decode every picture on each step
    readonly property real _dpr: Screen.devicePixelRatio
    function _bucket(px, step) { return Math.max(step, Math.ceil(px / step) * step) }

    // the picture rectangle: fit the clip's aspect inside the cell
    readonly property real _cellAspect: width / Math.max(1, height)
    readonly property real picW: aspect >= _cellAspect ? width : Math.round(height * aspect)
    readonly property real picH: aspect >= _cellAspect ? Math.round(width / aspect) : height

    // the well is the picture's own rectangle: letterboxed (anamorphic) pictures float on the panel, no grey bands
    Rectangle { anchors.fill: pic; radius: Theme.radiusFrame; color: Theme.well }
    Item {
        id: pic
        width: st.picW; height: st.picH
        anchors.centerIn: parent
        clip: true
        opacity: st.rating < 0 ? Theme.dimmedOpacity : 1
        Image {
            id: thumbImg
            anchors.fill: parent
            source: st.thumb
            asynchronous: true
            cache: true
            fillMode: Image.PreserveAspectCrop
            sourceSize.width: st._bucket(pic.width * st._dpr, 160)
            visible: !(st.position >= 0 && spr.status === Image.Ready)
        }
        Image {
            id: spr
            readonly property int cell: Math.min(st.count - 1, Math.floor(Math.max(0, st.position) * st.count))
            source: st._wantStrip ? st.strip : ""
            asynchronous: true
            cache: true
            visible: st.position >= 0 && status === Image.Ready
            width: pic.width * st.cols
            height: pic.height * st.rows
            sourceSize.height: st._bucket(pic.height * st._dpr, 90) * st.rows
            fillMode: Image.Stretch
            x: -(cell % st.cols) * pic.width
            y: -Math.floor(cell / st.cols) * pic.height
        }
        UiText {
            visible: st.pending || (thumbImg.status !== Image.Ready && !spr.visible)
            anchors.centerIn: parent
            role: "meta"
            text: st.pending ? "Getting to know it" : ""
        }
    }
    Rectangle { anchors.fill: pic; radius: Theme.radiusFrame; color: "transparent"; border.width: Theme.borderWidth; border.color: Theme.pictureEdge }
    Rectangle {   // skim line
        visible: st.position >= 0
        x: pic.x + st.position * pic.width - width / 2
        y: pic.y
        width: Theme.skimWidth
        height: pic.height
        color: Theme.skimmer
    }
    Rectangle {   // bottom-right plate: timecode while skimming, duration at rest
        readonly property string txt: st.position >= 0 && st.duration > 0 ? LD.timecode(st.position * st.duration, st.fps) : st.label
        visible: txt.length > 0 && pic.width > Theme.thumbWidth * 0.55
        anchors { right: pic.right; bottom: pic.bottom; margins: Theme.space1 }
        width: plate.implicitWidth + 2 * Theme.space2; height: plate.implicitHeight
        radius: Theme.radiusFrame; color: Theme.scrimLight
        UiText { id: plate; anchors.centerIn: parent; role: "meta"; color: Theme.textOnPicture; text: parent.txt }
    }
    Rectangle {   // bottom-left badge (1.6x), opposite the duration plate, clear of the letterbox edge
        visible: st.badge.length > 0 && pic.width > Theme.thumbWidth * 0.45
        x: pic.x + Theme.space1; y: pic.y + pic.height - height - Theme.space1
        width: bt.implicitWidth + 2 * Theme.space2; height: bt.implicitHeight; radius: Theme.radiusFrame; color: Theme.scrimLight
        UiText { id: bt; anchors.centerIn: parent; role: "meta"; color: Theme.textOnPicture; text: st.badge }
    }
    Rectangle {   // top-right attention mark
        visible: st.attention
        x: pic.x + pic.width - width - Theme.space1; y: pic.y + Theme.space1
        width: Theme.iconSize; height: width; radius: Theme.radiusFrame; color: Theme.scrimLight
        Icon { anchors.centerIn: parent; name: "warning"; size: Theme.iconSize - 4; color: Theme.warn }
        HoverHandler { id: attHover }
        Tooltip { text: st.attentionText; shown: attHover.hovered }
    }
    Rectangle {   // yellow selection, 2 px outside the picture
        x: pic.x - Theme.selectWidth; y: pic.y - Theme.selectWidth
        width: pic.width + 2 * Theme.selectWidth; height: pic.height + 2 * Theme.selectWidth
        radius: Theme.radiusFrame + Theme.selectWidth; color: "transparent"
        border.width: Theme.selectWidth; border.color: Theme.select
        opacity: st.selected ? 1 : 0
        Behavior on opacity { NumberAnimation { duration: Theme.durationFast; easing.type: Theme.easing } }
    }
    Rectangle {   // keyboard focus: the shared focus ring geometry, outside the selection
        visible: st.focusShown && st.current && Theme.keyboardFocus
        x: pic.x - Theme.selectWidth - Theme.focusGap - Theme.focusWidth; y: pic.y - Theme.selectWidth - Theme.focusGap - Theme.focusWidth
        width: pic.width + 2 * (Theme.selectWidth + Theme.focusGap + Theme.focusWidth); height: pic.height + 2 * (Theme.selectWidth + Theme.focusGap + Theme.focusWidth)
        radius: Theme.radius + Theme.focusGap; color: "transparent"
        border.width: Theme.focusWidth; border.color: Theme.focusRing
    }
}
