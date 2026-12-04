/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import ".."
import "../controls"
import "../controls/Tools.js" as Tools

// Loads cards/<Kind>Card.qml (falls back to PlaceholderCard.qml) and binds the "set by the chat" properties of
// CardFrame (README 2.2). Used by the conversation (MessageDelegate) and by the pinned stack, so a card looks and
// behaves the same in both places. Emits pinToggled when the artist pins or unpins it.
Item {
    id: host
    property string cardId: ""
    property string cardKind: ""
    property var payload: ({})
    property string cardState: "live"
    property var ui: ({})
    property string taskId: ""
    property var time: undefined          // when the card was posted: earlier than this session = restored (README 2.9)
    property bool animateAppear: true
    // create heavy cards off the critical path (incubated over several frames) when they come into view by scrolling;
    // new cards are created at once so they can animate in
    property bool asynchronous: false
    readonly property Item card: loader.item
    signal pinToggled(string cardId, bool pinned)

    implicitHeight: loader.item ? loader.item.implicitHeight : 0
    // Folded cards are stood in for by a header-only card (cards/CollapsedCard.qml) once the real card has recorded its
    // header (ui.lastTitle): a long conversation of finished cards then costs a title bar each, not their pictures,
    // lists and scopes. The pinned stack always shows the real card (standIn false).
    property bool standIn: true
    readonly property bool folded: ui && ui.expanded !== undefined ? ui.expanded === false
                                                                   : (cardState === "done" || cardState === "superseded")
    readonly property bool light: standIn && Theme.foldedStandIns && folded && !!ui && ui.lastTitle !== undefined
    width: parent ? parent.width : Theme.cardMaxWidth

    Loader {
        id: loader
        width: Math.min(host.width, Theme.cardMaxWidthFor(host.cardKind))
        property bool fellBack: false
        asynchronous: host.asynchronous
        source: !host.cardKind.length ? "" : host.light ? Qt.resolvedUrl("../cards/CollapsedCard.qml")
                                                          : Qt.resolvedUrl("../cards/" + Tools.cardFile(host.cardKind))
        onStatusChanged: {
            if (status === Loader.Error && !fellBack) {
                fellBack = true
                source = Qt.resolvedUrl("../cards/PlaceholderCard.qml")
            }
        }
        onLoaded: {
            var c = item
            c.animateAppear = host.animateAppear
            if (c.restored !== undefined && host.time !== undefined && host.time !== null)
                c.restored = new Date(host.time).getTime() < Theme.sessionStart
            c.width = Qt.binding(function () { return loader.width })
            c.cardId = Qt.binding(function () { return host.cardId })
            c.kind = Qt.binding(function () { return host.cardKind })
            c.taskId = Qt.binding(function () { return host.taskId })
            c.payload = Qt.binding(function () { return host.payload })
            c.cardState = Qt.binding(function () { return host.cardState || "live" })
            c.ui = Qt.binding(function () { return host.ui })
            c.agentBusy = Qt.binding(function () { return typeof chat !== "undefined" && chat.busy })
            if (c.pinToggled)
                c.pinToggled.connect(function (p) { host.pinToggled(host.cardId, p) })
        }
    }
}
