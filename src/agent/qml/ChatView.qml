/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import QtQuick.Layouts
import "."
import "controls"
import "views"
import "controls/Tools.js" as Tools

// The chat column (DESIGN.md): header (library, status chips, agent activity) / library (folded to one line) /
// pinned cards (sticky, at most Theme.pinnedMax) / conversation (virtualised) / composer. Files dropped anywhere on
// the column start ingest. Talks to the application only through the context object "chat" (src/agent/README.md).
// Keyboard: Cmd+K focuses the composer, Cmd+. (or the composer's Stop button) stops the running task; Esc never stops anything, Tab moves through
// header, library, pinned stack, conversation and composer; in the conversation PageUp/PageDown/Home/End scroll.
Rectangle {
    id: root
    objectName: "chatRoot"
    color: Theme.canvas
    implicitWidth: 520
    implicitHeight: 900

    // ---- API used by the dock (chatdock.cpp) and by cards
    function focusComposer() { composer.focusField() }
    function attach(item) { composer.attach(item) }

    // ---- conversation bookkeeping
    property string highlightId: ""
    property var pinnedIds: []
    property bool ready: false
    property var _seen: ({})
    property var _new: ({})
    readonly property int count: typeof chat !== "undefined" ? chat.messages.count : 0

    function claimFresh(id) {
        if (!id || _seen[id]) return false
        _seen[id] = true
        return ready && !!_new[id]
    }
    function msgAt(i) {
        var m = chat.messages.get(i)
        return m
    }
    function indexOfId(id) {
        for (var i = count - 1; i >= 0; --i)
            if (chat.messages.get(i).id === id) return i
        return -1
    }

    // ---- pinning: ui.pinned + ui.pinnedAt in the model are the truth; pinnedIds mirrors them, oldest first
    function scanPinned() {
        var found = []
        for (var i = 0; i < count; ++i) {
            var m = chat.messages.get(i)
            if (m.kind !== "card") continue
            var u = Tools.obj(m.ui)
            if (u.pinned === true) found.push({ id: m.id, at: u.pinnedAt || i })
        }
        found.sort(function (a, b) { return a.at - b.at })
        var ids = found.map(function (f) { return f.id })
        while (ids.length > Theme.pinnedMax) chat.setCardUi(ids.shift(), { pinned: false })
        pinnedIds = ids
    }
    function setPinned(id, p) {
        var ids = pinnedIds.filter(function (x) { return x !== id })
        if (p) {
            ids.push(id)
            while (ids.length > Theme.pinnedMax) chat.setCardUi(ids.shift(), { pinned: false })   // the oldest goes back
            chat.setCardUi(id, { pinned: true, pinnedAt: Date.now() })
            pinnedStack.expanded = true
        } else {
            chat.setCardUi(id, { pinned: false })
        }
        pinnedIds = ids
    }

    // a tool line, a "card:<id>" link or the stack asks to show a card: scroll to it, expand it, outline it briefly
    function revealCard(id) {
        if (pinnedIds.indexOf(id) >= 0) {
            pinnedStack.expanded = true
            flash(id)
            return
        }
        var i = indexOfId(id)
        if (i < 0) return
        var m = chat.messages.get(i)
        if (m.kind === "card" && Tools.obj(m.ui).expanded === false) chat.setCardUi(id, { expanded: true })
        list.stick = false
        list.positionViewAtIndex(i, ListView.Contain)
        flash(id)
    }
    // VoiceOver hears what arrives (KA-8): a proposal ready to review, a question for the artist, a hands-on panel
    function announceCard(m) {
        var p = Tools.obj(m.payload)
        var what = { proposal: "A version is ready to review", choice: "The assistant asks you to choose", task: "",
                     notice: "", ingest: "", setup: "Set-up done" }[m.card]   // m.kind is "card" for every card
        if (what === undefined) what = (p.title || m.card) + " panel opened"
        if (what.length) announce(what + (p.title && what.indexOf(p.title) < 0 ? ": " + p.title : ""))
    }
    property string lastAnnouncement: ""   // what VoiceOver was last asked to say (tests read it)
    function announce(text) { if (text && text.length) { lastAnnouncement = text; root.Accessible.announce(text) } }
    function flash(id) { highlightId = id; flashTimer.restart() }
    Timer { id: flashTimer; interval: 1200; onTriggered: root.highlightId = "" }

    function runningTaskId() {
        for (var i = count - 1; i >= 0 && i >= count - 200; --i) {
            var m = chat.messages.get(i)
            if (m.taskId && (m.state === "running" || m.state === "streaming")) return m.taskId
        }
        for (i = count - 1; i >= 0 && i >= count - 200; --i)
            if (chat.messages.get(i).taskId) return chat.messages.get(i).taskId
        return ""
    }
    function cancelRunning() {
        if (!chat.busy) return
        chat.cancelTask(runningTaskId())
    }
    // Retry after an error: re-send the artist's last request (with its attachments and context). A runtime that
    // offers chat.retry(taskId) gets that instead, so it can resume rather than start over.
    function retryLast(taskId) {
        if (typeof chat === "undefined") return
        if (typeof chat.retry === "function") { chat.retry(taskId || ""); return }
        for (var i = count - 1; i >= 0; --i) {
            var m = chat.messages.get(i)
            if (m.kind === "user") {
                chat.send(m.text || "", Tools.obj(m.attachments, []))
                list.jumpToEnd()
                return
            }
        }
    }
    function rebuildHistory() {
        var h = []
        for (var i = 0; i < count; ++i) {
            var m = chat.messages.get(i)
            if (m.kind === "user" && m.text && m.text.length) h.push(m.text)
        }
        composer.history = h.slice(-50)
    }

    Connections {
        target: typeof chat !== "undefined" ? chat.messages : null
        function onRowsInserted(parent, first, last) {
            var pinChange = false
            var h = composer.history
            var hChanged = false
            for (var i = first; i <= last; ++i) {
                var m = chat.messages.get(i)
                if (root.ready) root._new[m.id] = true
                if ((!list.stick || list.holding) && (m.kind === "user" || m.kind === "agent" || m.kind === "card")) list.unseen++
                if (m.kind === "card" && Tools.obj(m.ui).pinned === true) pinChange = true
                if (root.ready && m.kind === "card") root.announceCard(m)
                if (m.kind === "user" && m.text && m.text.length) { h = h.concat([m.text]); hChanged = true }
            }
            if (hChanged) composer.history = h.slice(-50)
            if (pinChange) root.scanPinned()
        }
        function onRowsRemoved() { root.pinnedIds = root.pinnedIds.filter(function (id) { return root.indexOfId(id) >= 0 }) }
        function onModelReset() { root._seen = ({}); list.unseen = 0; list.stick = true; root.scanPinned(); root.rebuildHistory() }   // a cleared conversation follows its end again
        // a card pinned or unpinned by its own button (ui.pinned) must reach the stack even if its delegate is gone (G)
        function onDataChanged(topLeft, bottomRight) {
            for (var i = topLeft.row; i <= bottomRight.row; ++i) {
                var m = chat.messages.get(i)
                if (!m || m.kind !== "card") continue
                var p = Tools.obj(m.ui).pinned === true
                if (p !== (root.pinnedIds.indexOf(m.id) >= 0)) { root.scanPinned(); if (p) pinnedStack.expanded = true; return }
            }
        }
    }
    Component.onCompleted: {
        scanPinned()
        rebuildHistory()
        list.snapEnd()
        Qt.callLater(function () { root.ready = true })
        applyPreview()
    }
    // the standalone preview's MockChat exposes its fixture; "preview" sets states a still frame cannot reach
    // (a drag hovering, text being typed). Never present in the application.
    function applyPreview() {
        var f = (typeof chat !== "undefined" && chat.fixture) ? chat.fixture : null
        if (!f) return
        if (f.agentConnected === false) chat.agentConnected = false
        var p = f.preview || {}
        if (p.drop) { drop.demo = true; drop.count = p.dropCount || 1; drop.demoAttach = p.dropAttach === true }
        if (p.composerText) { composer.text = p.composerText; composer.focusField() }
        if (p.scrollTo !== undefined) Qt.callLater(function () { list.stick = false; list.positionViewAtIndex(p.scrollTo, ListView.Beginning) })
    }

    // ---- shortcuts (Ctrl is Cmd on macOS)
    // The chat's commands live in the menu bar (Chat menu, chatdock.cpp: ⌘K ask, ⌘. stop, ⌥⌘L library, ⌥⌘P pin,
    // ⇧⌘P pinned cards), so they work wherever the focus is and can be reassigned in Configure Shortcuts.
    Connections {
        target: typeof chat !== "undefined" ? chat : null
        ignoreUnknownSignals: true
        function onCommandRequested(name) {
            if (name === "focus") root.focusComposer()
            else if (name === "stop") root.cancelRunning()
            else if (name === "library") { if (librarySection.visible) librarySection.flip() }
            else if (name === "pin") root.pinCurrentCard()
            else if (name === "pinned") { if (root.pinnedIds.length) pinnedStack.expanded = !pinnedStack.expanded }
        }
    }
    // the card the artist is in (keyboard focus inside it), else the newest card
    function pinCurrentCard() {
        if (!chat || !chat.messages) return
        var id = ""
        var item = Window.activeFocusItem
        while (item) { if (item.cardId !== undefined && item.kind !== undefined && String(item.cardId).length) { id = String(item.cardId); break } item = item.parent }
        for (var i = chat.messages.count - 1; !id.length && i >= 0; --i) {
            var m = chat.messages.get(i)
            if (m.kind === "card") id = m.id
        }
        if (id.length) setPinned(id, pinnedIds.indexOf(id) < 0)
    }

    ColumnLayout {
        anchors.fill: parent
        spacing: 0

        ChatHeader { Layout.fillWidth: true; onRevealRequested: function (id) { root.revealCard(id) } }

        LibrarySection {
            id: librarySection
            Layout.fillWidth: true
            Layout.preferredHeight: implicitHeight
            maxHeight: root.height * 0.45
            visible: typeof chat !== "undefined" && chat.library && (chat.library.name || chat.library.summary) ? true : false
        }

        PinnedStack {
            id: pinnedStack
            Layout.fillWidth: true
            Layout.preferredHeight: implicitHeight
            ids: root.pinnedIds
            maxHeight: root.height * 0.36
            onUnpinRequested: function (id) { root.setPinned(id, false) }
        }

        // ---- conversation
        Item {
            Layout.fillWidth: true
            Layout.fillHeight: true

            ListView {
                id: list
                objectName: "messageList"
                // the "Latest" pill sits in an opaque band over the list's foot (G6-17, L7): no card control shows under the
                // pill, so a click on a visible control always reaches it. The list keeps its height (nothing moves when
                // the band appears); bottomMargin lets the newest row scroll clear of the band.
                anchors.fill: parent
                bottomMargin: jumpBand.height
                clip: true
                model: typeof chat !== "undefined" ? chat.messages : null
                spacing: 0
                cacheBuffer: 1000
                reuseItems: false                 // rows bind everything from the model; re-creation is cheap
                activeFocusOnTab: true
                keyNavigationEnabled: false
                boundsBehavior: Flickable.DragOverBounds
                boundsMovement: Flickable.StopAtBounds
                flickDeceleration: 3000
                maximumFlickVelocity: 4000
                pixelAligned: true
                header: Item { height: Theme.space4; width: 1 }
                // the conversation is top-aligned: a bottom-aligned short conversation moved every card whenever any card grew
                topMargin: 0
                footer: Item { height: Theme.space6; width: 1 }
                delegate: MessageDelegate { chatView: root }

                // ---- auto-scroll that never fights the artist: follow the end only while the view is at the end
                property bool stick: true
                // a follow still under way (or stalled in a window that is not drawn) must never move the list later,
                // after the artist (or a reveal) took it elsewhere
                onStickChanged: if (!stick) { follow.stop(); following = false }
                property bool following: false
                property int unseen: 0
                readonly property real endY: Math.max(originY, originY + contentHeight - height + bottomMargin)   // a short conversation stays top-aligned
                function nearEnd() { return contentY >= endY - Theme.space8 }
                onMovingChanged: if (!moving && !following) { stick = nearEnd(); if (stick) unseen = 0 }
                onDraggingChanged: if (dragging) { stick = false; follow.stop() }
                onContentYChanged: if ((moving || dragging) && !following) stick = nearEnd()
                // never move the conversation under the pointer: while the pointer is over the list (or within a second of
                // a click or key) auto-follow waits; contentY stays, so the card being worked on keeps its place
                property bool workedOn: false
                readonly property bool holding: inputHold.running || pressHold.running || workedOn || list.dragging || list.flicking
                onHoldingChanged: if (!holding && stick) { unseen = 0; Qt.callLater(scrollToEnd) }
                onContentHeightChanged: if (stick) Qt.callLater(scrollToEnd)
                onHeightChanged: if (stick) Qt.callLater(scrollToEnd)
                onCountChanged: { if (count === 0) { stick = true; unseen = 0 } if (stick) Qt.callLater(scrollToEnd) }
                function scrollToEnd() {
                    if (holding) return
                    if (!stick || endY <= contentY + 0.5 && endY >= contentY - 0.5) return
                    if (endY - contentY > height * 1.5 || endY < contentY || Theme.motionScale === 0) {
                        follow.stop()
                        following = true; snapEnd(); following = false
                    } else {
                        follow.to = endY
                        follow.restart()
                    }
                }
                // positionViewAtEnd ignores bottomMargin: then the rest of the way, so the newest row clears the band
                function snapEnd() { positionViewAtEnd(); contentY = endY }
                function jumpToEnd() { inputHold.stop(); pressHold.stop(); workedOn = false; stick = true; unseen = 0; snapEnd(); Qt.callLater(scrollToEnd) }
                NumberAnimation {
                    id: follow
                    target: list; property: "contentY"
                    duration: Theme.duration; easing.type: Theme.easing
                    onStarted: list.following = true
                    onStopped: { list.following = false; if (list.stick) Qt.callLater(list.scrollToEnd) }   // the end moved meanwhile (L1)
                }
                // watchdog (L1): a list that should follow but is not at its end (a re-layout arrived while it was held,
                // or a delegate resized after the last follow) catches up; while held, the pill says there is more below
                readonly property bool behind: count > 0 && endY - contentY > Theme.space8
                property bool lagging: false
                // (an animation that has not reached the end in 400 ms is stalled, e.g. in a window that is not drawn: jump)
                Timer {
                    interval: 400; repeat: true
                    running: list.stick && list.behind
                    onTriggered: {
                        if (!list.holding) { follow.stop(); list.following = true; list.snapEnd(); list.following = false }
                        list.lagging = list.stick && list.behind && list.holding
                    }
                    onRunningChanged: if (!running) list.lagging = false
                }

                Keys.onPressed: function (event) {
                    var page = list.height * 0.85
                    if (event.key === Qt.Key_PageDown || event.key === Qt.Key_Space) list.contentY = Math.min(list.endY, list.contentY + page)
                    else if (event.key === Qt.Key_PageUp) list.contentY = Math.max(list.originY, list.contentY - page)
                    else if (event.key === Qt.Key_Down) list.contentY = Math.min(list.endY, list.contentY + Theme.space8)
                    else if (event.key === Qt.Key_Up) list.contentY = Math.max(list.originY, list.contentY - Theme.space8)
                    else if (event.key === Qt.Key_Home) list.positionViewAtBeginning()
                    else if (event.key === Qt.Key_End) { list.jumpToEnd(); event.accepted = true; return }
                    else return
                    list.stick = list.nearEnd()
                    event.accepted = true
                }
                FocusRing { anchors.fill: parent; target: list; shown: list.activeFocus && Theme.keyboardFocus; targetRadius: 0 }
            }
            // the pointer is "working" over the list while it moved within the last 1.5 s (a resting pointer does not
            // stop new replies from coming into view)
            HoverHandler { id: pointerOver; onPointChanged: inputHold.restart() }   // on the list's parent (same area); a handler targeting the ListView crashed its destructor
            Timer { id: inputHold; interval: 1500 }
            // after a click on a card, its result (a status line, a re-layout) arrives seconds later: keep still meanwhile
            Timer { id: pressHold; interval: 6000 }
            Connections { target: typeof chat !== "undefined" ? chat : null; ignoreUnknownSignals: true
                          function onPointerPressed() { if (pointerOver.hovered) { pressHold.restart(); list.workedOn = true } } }
            // after a click in the list, the list stays where it is until the pointer leaves it (the artist is working on a
            // card); new messages then show the "new messages" pill instead of moving the card
            Connections { target: pointerOver; function onHoveredChanged() { if (!pointerOver.hovered) list.workedOn = false } }

            // a slim scroll indicator (overlay, macOS style: visible while scrolling)
            Rectangle {
                visible: list.contentHeight > list.height
                x: list.width - width - Theme.space1
                width: Theme.space2
                radius: width / 2
                color: Theme.text3
                height: Math.max(Theme.space7, list.height * list.visibleArea.heightRatio)
                y: list.visibleArea.yPosition * list.height
                opacity: list.moving ? 0.8 : 0
                Behavior on opacity { NumberAnimation { duration: Theme.durationSlow } }
            }

            FirstRun {
                anchors.fill: parent
                visible: root.count === 0 && !librarySection.visible
                dropHover: drop.containsDrag
            }
            // an empty conversation over footage that is already in (L4): no "drop footage", no ingest steps
            EmptyState {
                objectName: "emptyLibrary"
                anchors.fill: parent
                visible: root.count === 0 && librarySection.visible
                icon: "sparkle"
                title: "What shall we make?"
                text: "Describe a cut, a look or a change to " + (chat.library && chat.library.name ? chat.library.name : "this footage")
                      + ". Changes come back as versions you keep or let go."
                dropTarget: drop.containsDrag
            }

            // "jump to latest" lives in its own band under the list (never over a card): shown when the artist scrolled
            // up, when new messages arrived while the list was held, or when a following list fell behind its end
            Item {
                id: jumpBand
                objectName: "jumpBand"
                anchors.left: parent.left; anchors.right: parent.right; anchors.bottom: parent.bottom
                height: jump.height + 2 * Theme.space2
                visible: jump.shown
                Rectangle { anchors.fill: parent; color: Theme.canvas }
                Rectangle { anchors.top: parent.top; width: parent.width; height: Theme.borderWidth; color: Theme.hairline }
                MouseArea { anchors.fill: parent; acceptedButtons: Qt.AllButtons; onWheel: (w) => w.accepted = false }   // the band swallows clicks, not scrolling
            }
            Rectangle {
                id: jump
                objectName: "jumpToLatest"
                readonly property bool shown: list.behind && (!list.stick || (list.holding && list.unseen > 0) || list.lagging)
                anchors.horizontalCenter: parent.horizontalCenter
                anchors.verticalCenter: jumpBand.verticalCenter
                opacity: shown ? 1 : 0
                visible: shown
                height: Theme.controlHeight
                width: jumpRow.implicitWidth + 2 * Theme.space5
                radius: height / 2
                color: jm.containsMouse ? Theme.controlHover : Theme.control
                border.width: Theme.borderWidth
                border.color: Theme.hairlineStrong
                Accessible.role: Accessible.Button
                Accessible.name: jumpText.text
                Accessible.onPressAction: list.jumpToEnd()
                Row {
                    id: jumpRow
                    anchors.centerIn: parent
                    spacing: Theme.space2
                    Icon { name: "chevron-down"; size: Theme.iconSize - 2; color: Theme.textPrimary; anchors.verticalCenter: parent.verticalCenter }
                    UiText { id: jumpText; color: Theme.textPrimary; anchors.verticalCenter: parent.verticalCenter
                             text: { var n = Math.min(list.unseen, list.count); return n > 0 ? (n === 1 ? "1 new message" : n + " new messages") : "Latest" } }
                }
                MouseArea { id: jm; anchors.fill: parent; hoverEnabled: true; cursorShape: Qt.PointingHandCursor; onClicked: list.jumpToEnd() }
            }
        }

        Composer {
            id: composer
            empty: root.count === 0
            Layout.fillWidth: true
            onSent: list.jumpToEnd()
            onCancelRequested: root.cancelRunning()
            onEscaped: list.forceActiveFocus()
        }
    }

    // ---- files and folders from the Finder, anywhere on the column (Option: attach instead)
    DropOverlay {
        id: drop
        anchors.fill: parent
        attachZone: composer
        onAttachRequested: function (item) { composer.attach(item) }
    }
}
