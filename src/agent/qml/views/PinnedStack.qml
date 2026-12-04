/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import QtQuick.Layouts
import ".."
import "../controls"
import "../controls/Tools.js" as Tools
import "Labels.js" as Labels

// The sticky stack of pinned cards (at most Theme.pinnedMax) between the library and the conversation, so a tool in
// use is not scrolled away. ids comes from ChatView (oldest first). The stack folds to one line ("Pinned  Colour ·
// Trim"); it scrolls inside when the cards are taller than maxHeight. Unpinning (the card's own pin button, or
// unpin()) returns the card to its place in the stream.
Rectangle {
    id: stack
    objectName: "pinnedStack"
    property var ids: []
    property bool expanded: true
    property real maxHeight: 400          // ChatView binds a share of the column height
    // accordion: only one pinned card is open at a time (default: the latest pinned), the others show their title
    // bar above it, so with two pins both stay reachable in a short stack. Expanding a closed one opens it.
    property int openIndex: ids.length - 1
    signal unpinRequested(string cardId)
    signal revealRequested(string cardId)
    signal toggled(bool expanded)

    // the message objects of the pinned ids, refreshed when the model changes (at most two lookups per change)
    property var msgs: []
    function refresh() {
        var out = []
        for (var i = 0; i < ids.length; ++i) {
            var m = (typeof chat !== "undefined") ? chat.message(ids[i]) : null
            if (m && m.id) out.push(m)
        }
        msgs = out
        rev++
    }
    property int rev: 0
    onIdsChanged: { openIndex = ids.length - 1; refresh() }
    Connections {
        target: typeof chat !== "undefined" ? chat.messages : null
        // only rows that hold a pinned card matter: a streamed chunk elsewhere (dataChanged on one agent row, ~60 Hz)
        // costs one id lookup per changed row and nothing else
        function onDataChanged(topLeft, bottomRight) {
            if (!stack.ids.length) return
            var from = topLeft.row, to = bottomRight.row
            if (to - from > 64) { refreshLater.restart(); return }       // a big change: refresh all, coalesced
            for (var r = from; r <= to; ++r) {
                var m = chat.messages.get(r)
                if (m && stack.ids.indexOf(m.id) >= 0) { refreshLater.restart(); return }
            }
        }
    }
    Timer { id: refreshLater; interval: 16; onTriggered: stack.refresh() }

    visible: ids.length > 0
    color: Theme.canvas
    clip: true
    implicitHeight: ids.length === 0 ? 0 : head.height + (expanded ? Math.min(flick.contentHeight, maxHeight) : 0) + Theme.borderWidth
    Behavior on implicitHeight { enabled: Theme.motionScale > 0; NumberAnimation { duration: Theme.durationSlow; easing.type: Theme.easing } }

    FocusScope {
        id: head
        width: parent.width
        height: Theme.titleBarHeight
        activeFocusOnTab: true
        Keys.onSpacePressed: stack.flip()
        Keys.onReturnPressed: stack.flip()
        Rectangle { anchors.fill: parent; color: Theme.panelAlt }
        RowLayout {
            anchors.fill: parent
            anchors.leftMargin: Theme.margin
            anchors.rightMargin: Theme.margin
            spacing: Theme.space3
            Icon { name: "chevron-right"; size: Theme.iconSize - 2; color: Theme.text2
                   rotation: stack.expanded ? 90 : 0
                   Behavior on rotation { NumberAnimation { duration: Theme.duration; easing.type: Theme.easing } } }
            Icon { name: "pinned"; size: Theme.iconSize - 2; color: Theme.text2 }
            UiText { text: "Pinned"; color: Theme.textPrimary; font.weight: Theme.fontWeightMedium }
            UiText {
                Layout.fillWidth: true
                elide: Text.ElideRight
                color: Theme.text2
                text: stack.msgs.map(function (m) { return Labels.cardTitle(m.card, Tools.obj(m.payload)) }).join("  ·  ")
            }
            UiText { role: "meta"; text: stack.ids.length + " / " + Theme.pinnedMax }
        }
        FocusRing { target: head; shown: head.activeFocus }
        MouseArea { anchors.fill: parent; onClicked: { head.forceActiveFocus(); stack.flip() } }
    }
    function flip() { expanded = !expanded; toggled(expanded) }

    Flickable {
        id: flick
        y: head.height
        width: parent.width
        height: Math.min(contentHeight, stack.maxHeight)
        contentHeight: col.implicitHeight + 2 * Theme.space4
        boundsBehavior: Flickable.StopAtBounds
        interactive: contentHeight > height
        visible: stack.expanded
        clip: true
        Item {
            id: col
            x: Theme.margin
            y: Theme.space4
            width: flick.width - 2 * Theme.margin
            // closed cards (title bars) first, the open card last, so the open one never pushes the others away
            implicitHeight: { var h = 0, n = 0; for (var i = 0; i < rep.count; ++i) { var it = rep.itemAt(i); if (it) { h += it.implicitHeight; n++ } }
                              return h + Math.max(0, n - 1) * Theme.space4 }
            Repeater {
                id: rep
                model: stack.ids          // changes only when pinning: delegates (and the cards' own state) survive updates
                CardHost {
                    id: pinnedHost
                    standIn: false
                    required property string modelData
                    required property int index
                    readonly property bool open: index === stack.openIndex
                    // position: closed cards in pin order, then the open card
                    y: { var yy = 0; for (var i = 0; i < rep.count; ++i) { var it = rep.itemAt(i); if (!it || it === pinnedHost) continue
                             var before = open ? true : (!it.open && i < index); if (before) yy += it.implicitHeight + Theme.space4 }
                         return yy }
                    width: col.width
                    cardId: modelData
                    animateAppear: true
                    property var rawUi: ({})
                    ui: stack.ids.length > 1 ? Object.assign({}, rawUi, { expanded: open }) : rawUi
                    // only re-assign what really changed, so a stream elsewhere does not re-bind the card
                    property string sig: ""
                    function pull() {
                        var m = typeof chat !== "undefined" ? chat.message(modelData) : null
                        if (!m || !m.id) return
                        // a per-message revision from ChatController when it has one; else a signature of the row
                        var s = m.rev !== undefined ? String(m.rev) : JSON.stringify([m.payload, m.state, m.ui, m.card, m.taskId])
                        if (s === sig) return
                        sig = s
                        cardKind = m.card || ""
                        payload = Tools.obj(m.payload)
                        cardState = m.state || "live"
                        rawUi = Tools.obj(m.ui)
                        taskId = m.taskId || ""
                    }
                    Component.onCompleted: pull()
                    Connections { target: stack; function onRevChanged() { pinnedHost.pull() } }
                    Connections {
                        target: pinnedHost.card
                        ignoreUnknownSignals: true
                        function onExpandToggled(e) { if (e) stack.openIndex = pinnedHost.index
                                                      else if (pinnedHost.open && stack.ids.length > 1) stack.openIndex = (pinnedHost.index + 1) % stack.ids.length }
                    }
                    onPinToggled: function (id, p) { if (!p) stack.unpinRequested(id) }
                }
            }
        }
    }
    Rectangle { anchors.bottom: parent.bottom; width: parent.width; height: Theme.borderWidth; color: Theme.edge }
}
