/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import QtQuick.Layouts
import QtCore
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
        clearOfBand(i)
        flash(id)
    }
    // positionViewAtIndex(Contain) knows nothing of the "Latest" band over the list's foot, and un-sticking the list
    // shows that band: the card's foot (its control row) would sit under it. Scroll on by what the band hides, so the
    // whole card stands in the clear part (a card taller than that keeps its top in view).
    function clearOfBand(i) {
        var it = list.itemAtIndex(i)
        if (!it) return
        var clear = list.height - jumpBand.height
        var foot = it.y - list.contentY + it.height
        if (foot > clear && it.height <= clear)
            list.contentY = Math.min(list.contentY + foot - clear, list.endY)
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
        if (typeof chat !== "undefined" && chat && chat.viewReady) chat.viewReady() // [latency]
        try { paneShare = JSON.parse(paneStore.value("shares", "{}")) } catch (e) { paneShare = {} }
        if (typeof chat !== "undefined" && chat && !Theme.chatRef) Theme.chatRef = chat
        scanPinned()
        rebuildHistory()
        list.snapEnd()
        Qt.callLater(function () { root.ready = true })
        applyPreview()
        loadLayout()
    }
    // the standalone preview's MockChat exposes its fixture; "preview" sets states a still frame cannot reach
    // (a drag hovering, text being typed). Never present in the application.
    function applyPreview() {
        var f = (typeof chat !== "undefined" && chat.fixture) ? chat.fixture : null
        if (!f) return
        if (f.agentConnected === false) chat.agentConnected = false
        var p = f.preview || {}
        if (p.drop) { drop.demo = true; drop.count = p.dropCount || 1; drop.demoAttach = p.dropAttach === true }
        if (p.tab) root.tab = p.tab
        if (p.sidebarHidden !== undefined) root.sidebarHidden = p.sidebarHidden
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
            else if (name.indexOf("tab:") === 0) root.chooseTab(name.substring(4))
            else if (name === "sidebar") root.sidebarHidden = !root.sidebarHidden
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

    // ======================================================================== [duet] panes (DESIGN.md D3)
    // sidebar | conversation (or Tasks) | task thread, each boundary a divider the artist drags; a double-click on a
    // divider folds the pane before it. Below Theme.foldWidth (or with the sidebar hidden) the chat folds to one
    // column with the pill tab bar, and a thread opens over the conversation with a back chevron. The viewer and the
    // cut are the docks beside the chat: they stay in view whatever the chat shows. Sizes and open panes are
    // remembered per window and per film (chat.setLayoutMemory / the agentic setting chatLayout).
    property var board: typeof chat !== "undefined" && chat && chat.board ? chat.board : null
    property string tab: "chat"
    property bool sidebarHidden: false
    property real sidebarW: Theme.sidebarWidth
    property real threadW: Theme.threadWidth
    readonly property bool wide: width >= Theme.foldWidth && !sidebarHidden
    readonly property string openThread: board ? board.openId : ""
    // [chatonly] the panes on the right: one per open task thread (a subagent's work), side by side, stacked when narrow
    readonly property var paneIds: board && board.openIds ? board.openIds : (openThread.length ? [openThread] : [])
    readonly property int nPanes: paneIds.length
    // [integration] with a thread open the panes give way before the thread goes over the conversation: the sidebar and
    // the thread shrink towards their minimum widths (the artist's own sizes come back when there is room again)
    readonly property real _room: width - 2 * Theme.dividerWidth - Theme.conversationMin
    readonly property bool threadBeside: nPanes > 0 && _room - (wide ? Theme.sidebarMin : 0) - Theme.threadMin >= 0
    readonly property real sidebarShown: !threadBeside ? sidebarW : Math.max(Theme.sidebarMin, Math.min(sidebarW, _room - Math.min(threadW, Math.max(Theme.threadMin, _room - Theme.sidebarMin))))
    readonly property real threadShown: Math.max(Theme.threadMin, Math.min(threadW * Math.max(1, nPanes), _room - (wide ? sidebarShown : 0)))
    readonly property bool panesStacked: false   // side by side; when there is no room the front pane goes over the conversation
    readonly property bool threadOver: openThread.length > 0 && !threadBeside
    function chooseTab(name) {
        tab = name
        if (name === "chat") Qt.callLater(focusComposer)
    }
    function showFilms() { if (width >= Theme.foldWidth) sidebarHidden = false; else drawerOpen = true }
    function openThreadOf(id) { if (board) board.open(id) }
    // choosing a film that is not in the cut room OFFERS to open it there (the artist's own act; one plain line on Undo)
    property var filmOffer: null
    function offerFilm(film, title) { filmOffer = { film: film, title: title || "that film" } }
    function acceptFilmOffer() {
        var f = filmOffer
        filmOffer = null
        if (f) Tools.call(chat, "films.open", { film: f.film }, { origin: "qml:FilmOffer" }).then(function () {}, function (e) { root.announce(String(e)) })
    }
    // ---- remembered layout: one JSON setting {"<film>": {sidebarW, threadW, sidebarHidden}} (per window: the app has one)
    readonly property string filmKey: typeof chat !== "undefined" && chat && chat.library && chat.library.id ? chat.library.id : "default"
    property bool _layoutLoaded: false
    function loadLayout() {
        var all = {}
        try { all = JSON.parse(layoutStore.value("chatLayout", "{}")) } catch (e) { all = {} }
        var l = all[filmKey] || all["default"] || {}
        if (l.sidebarW) sidebarW = l.sidebarW
        if (l.threadW) threadW = l.threadW
        sidebarHidden = l.sidebarHidden === true
        // [chatonly] the panes that were open come back
        if (board && l.panes && l.panes.length) for (var i = 0; i < l.panes.length; ++i) board.open(l.panes[i])
        _layoutLoaded = true
    }
    function saveLayout() {
        if (!_layoutLoaded) return
        var all = {}
        try { all = JSON.parse(layoutStore.value("chatLayout", "{}")) } catch (e) { all = {} }
        all[filmKey] = { sidebarW: Math.round(sidebarW), threadW: Math.round(threadW), sidebarHidden: sidebarHidden, panes: paneIds.slice(0) }
        all["default"] = all[filmKey]
        layoutStore.setValue("chatLayout", JSON.stringify(all))
    }
    onFilmKeyChanged: loadLayout()
    onSidebarHiddenChanged: saveLayout()
    onPaneIdsChanged: layoutSave.restart()
    Timer { id: layoutSave; interval: 400; onTriggered: root.saveLayout() }
    onSidebarWChanged: layoutSave.restart()
    onThreadWChanged: layoutSave.restart()
    Settings { id: layoutStore; category: "agentic" }

    property var paneShare: ({})          // task id -> relative size (1 = an equal share)
    function shareOf(id) { return paneShare[id] > 0 ? paneShare[id] : 1 }
    function shareSum() { var t = 0; for (var i = 0; i < paneIds.length; ++i) t += shareOf(paneIds[i]); return t }
    function movePaneDivider(i, d) {      // between pane i and i + 1, by d pixels
        var total = panes.avail
        var a = paneIds[i], b = paneIds[i + 1], sum = shareSum()
        var pa = shareOf(a) / sum * total + d, pb = shareOf(b) / sum * total - d
        var minPx = Theme.threadMin * 0.6
        if (pa < minPx) { pb -= minPx - pa; pa = minPx }   // a drag past the limit stops at it instead of not moving
        if (pb < minPx) { pa -= minPx - pb; pb = minPx }
        if (pa < minPx || pb < minPx) return
        var m = Object.assign({}, paneShare)
        m[a] = pa / total * sum; m[b] = pb / total * sum
        paneShare = m
        paneStore.setValue("shares", JSON.stringify(m))
    }
    Settings { id: paneStore; category: "agenticPanes" }

    component Divider: Rectangle {
        id: dv
        property real minLeft: 0
        signal dragged(real dx)
        signal folded()
        Layout.fillHeight: true
        Layout.preferredWidth: Theme.dividerWidth
        color: dma.containsMouse || dma.pressed ? Theme.dividerHover : "transparent"
        Rectangle { anchors.horizontalCenter: parent.horizontalCenter; width: Theme.borderWidth; height: parent.height; color: Theme.divider }
        Accessible.role: Accessible.Separator
        Accessible.name: "Drag to resize; double-click to fold"
        MouseArea {
            id: dma
            anchors.fill: parent
            anchors.leftMargin: -Theme.space2; anchors.rightMargin: -Theme.space2
            hoverEnabled: true
            cursorShape: Qt.SplitHCursor
            property real x0: 0
            onPressed: (m) => x0 = m.x
            onPositionChanged: (m) => { if (pressed) dv.dragged(m.x - x0) }
            onDoubleClicked: dv.folded()
        }
    }

    RowLayout {
        anchors.fill: parent
        spacing: 0

    Sidebar {
        id: sidebar
        visible: root.wide
        Layout.fillHeight: true
        Layout.preferredWidth: root.sidebarShown
        tab: root.tab
        onTabRequested: (name) => root.chooseTab(name)
        onCollapseRequested: root.sidebarHidden = true
        onOpenRequested: (film, title) => root.offerFilm(film, title)
        onNewFilmRequested: { chat.startNewFilm(); root.chooseTab("chat"); root.announce("Drop the new film's footage on the conversation") }
        onSearchRequested: root.chooseTab("chat")
    }
    Divider {
        visible: root.wide
        onDragged: (dx) => root.sidebarW = Math.max(Theme.sidebarMin, Math.min(root.width - Theme.conversationMin - (root.threadBeside ? root.threadShown : 0), root.sidebarShown + dx))
        onFolded: root.sidebarHidden = true
    }

    ColumnLayout {
        Layout.fillWidth: true
        Layout.fillHeight: true
        spacing: 0
    Rectangle {   // the offer to open another film in the cut room
        objectName: "filmOffer"
        Layout.fillWidth: true
        Layout.margins: Theme.space4
        visible: !!root.filmOffer
        implicitHeight: offerCol.implicitHeight + 2 * Theme.space5
        radius: Theme.radiusCard
        color: Theme.cardSurface
        border.width: Theme.borderWidth
        border.color: Theme.cardBorder
        ColumnLayout {
            id: offerCol
            anchors.fill: parent
            anchors.margins: Theme.space5
            spacing: Theme.space4
            UiText { Layout.fillWidth: true; role: "body"; font.weight: Theme.fontWeightMedium
                     text: root.filmOffer ? "Switch to " + root.filmOffer.title + "?" : "" }
            UiText { Layout.fillWidth: true; role: "body"; color: Theme.text2
                     text: "This film stays as it is, kept. Undo starts fresh in the other one. Its tasks keep running either way." }
            RowLayout {
                Layout.fillWidth: true
                spacing: Theme.space4
                Button { Layout.fillWidth: true; text: "Not now"; onClicked: root.filmOffer = null }
                Button { objectName: "filmOfferOpen"; Layout.fillWidth: true; primary: true; text: "Open it"; onClicked: root.acceptFilmOffer() }
            }
        }
    }
    Item {
        Layout.fillWidth: true
        Layout.fillHeight: true
    TasksView {
        anchors.fill: parent
        visible: root.tab === "tasks" && !root.threadOver
        showTabs: !root.wide
        onTabRequested: (name) => root.chooseTab(name)
        onFilmsRequested: root.showFilms()
        onThreadRequested: (id) => root.openThreadOf(id)
    }
    TaskThread {
        anchors.fill: parent
        visible: root.threadOver
        showBack: true
        onBackRequested: root.board.close()
        onCloseRequested: root.board.close()
        onRevealCard: (id) => { root.board.close(); root.tab = "chat"; root.revealCard(id) }
    }
    ColumnLayout {
        id: conversationColumn
        anchors.fill: parent
        visible: root.tab !== "tasks" && !root.threadOver
        spacing: 0

        ChatHeader { Layout.fillWidth: true; onRevealRequested: function (id) { root.revealCard(id) }
                     showTabs: !root.wide; tab: root.tab
                     onTabRequested: (name) => root.chooseTab(name)
                     onFilmsRequested: root.showFilms() }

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
                objectName: "firstRun"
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
    }
    }

    Divider {
        visible: root.threadBeside
        onDragged: (dx) => root.threadW = Math.max(Theme.threadMin, Math.min(root.width - Theme.conversationMin - (root.wide ? root.sidebarShown : 0), root.threadShown - dx) / Math.max(1, root.nPanes))
        onFolded: root.board.close()
    }
    // [chatonly] one pane per open thread; the dividers between them drag, their shares are remembered
    Item {
        id: panes
        objectName: "threadPanes"
        visible: root.threadBeside
        Layout.fillHeight: true
        Layout.preferredWidth: root.threadShown
        Layout.maximumWidth: root.threadShown
        readonly property real avail: width - (root.nPanes - 1) * Theme.dividerWidth
        function xOf(i) { var t = 0; for (var j = 0; j < i; ++j) t += root.shareOf(root.paneIds[j]); return t / root.shareSum() * avail + i * Theme.dividerWidth }
        Repeater {
            model: root.threadBeside ? root.paneIds : []
            TaskThread {
                required property string modelData
                required property int index
                objectName: "pane_" + modelData
                taskId: modelData
                x: panes.xOf(index)
                width: root.shareOf(modelData) / root.shareSum() * panes.avail
                height: panes.height
                onCloseRequested: root.board.closePane(modelData)
                onRevealCard: (id) => { root.tab = "chat"; root.revealCard(id) }
            }
        }
        Repeater {
            model: root.threadBeside ? Math.max(0, root.nPanes - 1) : 0
            Rectangle {
                required property int index
                objectName: "paneDivider"
                x: panes.xOf(index + 1) - Theme.dividerWidth
                width: Theme.dividerWidth
                height: panes.height
                color: pdm.containsMouse || pdm.pressed ? Theme.dividerHover : Theme.divider
                MouseArea {
                    id: pdm
                    anchors.fill: parent
                    anchors.leftMargin: -Theme.space2; anchors.rightMargin: -Theme.space2
                    hoverEnabled: true
                    cursorShape: Qt.SplitHCursor
                    property real p0: 0
                    onPressed: (m) => p0 = mapToItem(root, m.x, m.y).x
                    onPositionChanged: (m) => { if (pressed) { var c = mapToItem(root, m.x, m.y).x; root.movePaneDivider(parent.index, c - p0); p0 = c } }
                }
            }
        }
    }
    }

    // ---- [duet] the films as a drawer over the folded column
    property bool drawerOpen: false
    MouseArea { anchors.fill: parent; visible: root.drawerOpen; onClicked: root.drawerOpen = false
                Rectangle { anchors.fill: parent; color: Theme.scrimLight } }
    Sidebar {
        objectName: "filmsDrawer"
        visible: root.drawerOpen && !root.wide
        anchors.top: parent.top; anchors.bottom: parent.bottom
        width: Math.min(Theme.sidebarWidth + Theme.space8, root.width * 0.85)
        tab: root.tab
        onTabRequested: (name) => { root.drawerOpen = false; root.chooseTab(name) }
        onCollapseRequested: root.drawerOpen = false
        onOpenRequested: (film, title) => { root.drawerOpen = false; root.offerFilm(film, title) }
        onNewFilmRequested: { chat.startNewFilm(); root.drawerOpen = false; root.chooseTab("chat") }
        onSearchRequested: root.drawerOpen = false
    }

    // ---- files and folders from the Finder, anywhere on the column (Option: attach instead)
    DropOverlay {
        id: drop
        anchors.fill: parent
        attachZone: composer
        onAttachRequested: function (item) { composer.attach(item) }
    }
}
