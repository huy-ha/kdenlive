/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import QtQuick.Layouts
import QtQuick.Controls.Basic as B
import "../.."
import "../../controls"
import "LibraryData.js" as LD

// The library browser, shared by the pinned panel (panels/LibraryPanel.qml) and the library card
// (cards/LibraryCard.qml):
//   [tree] [search ............] [grid|list] [size]
//   [tag filter chips ...]
//   tree | virtualised grid or list of clips (skimmable)
//   footer: counts, selection, the outcome of the last action
// It does not fetch: the owner sets lib (LD.normalise of library.get) and caller (a function (tool, args) -> Promise:
// Tools.call in the panel, CardFrame.call in a card). Every change to the project is a tool call through caller.
FocusScope {
    id: root
    readonly property bool takesKeys: true   // arrow keys navigate here, not the monitor (ChatController::eventFilter)
    // ---- set by the owner
    property var lib: LD.normalise(null)
    property var caller: null
    property var restrictTo: null            // card: only these clip ids, in this order
    property bool showTreeOption: true       // the panel has a tree; a card does not
    property bool editable: true             // false for finished cards: no rename / tag / rate
    property int maxBodyHeight: 0            // card: grow with content up to this, then scroll (0 = fill)
    property var initial: ({})               // persisted view state {view, thumb, tree, node, tags, expanded}
    signal viewStateChanged(var state)       // the owner persists it (card: saveUi; panel: Settings)
    signal clipOpened(var clip)

    // ---- view state
    readonly property bool narrow: width < Theme.narrowWidth
    property string viewMode: "grid"
    property real thumbSize: Theme.thumbWidth
    property bool treeShown: true
    property string scopeNode: "all"
    property var activeTags: []
    property var expanded: ({})
    property bool _restored: false
    function restore(st) {          // once, from the owner's persisted state (not a binding: no loops)
        st = st || {}
        if (st.view) viewMode = st.view
        if (st.thumb) thumbSize = st.thumb
        if (st.tree !== undefined) treeShown = st.tree
        if (st.node) scopeNode = st.node
        if (st.tags) activeTags = st.tags
        if (st.expanded) expanded = st.expanded
        _restored = true
    }
    property string query: ""

    // ---- selection (ids), current item (index into visibleClips), rename
    property var sel: ({})
    property int selRev: 0
    property int selCount: 0
    property int anchorIndex: -1
    property int currentIndex: -1
    property string renamingId: ""
    property real keySkim: -1
    property int clipRev: 0                  // bumped when a clip object is replaced (rename, tag, rate)
    // true while a view scrolls (and briefly after): tiles do not skim, so no sprite is fetched under a resting pointer
    readonly property bool scrolling: grid.moving || listView.moving || scrollTail.running
    Timer { id: scrollTail; interval: 150 }
    readonly property bool gridFocused: grid.activeFocus || listView.activeFocus || keyCatcher.activeFocus

    // ---- feedback line
    property string notice: ""
    property string noticeTone: "ok"         // ok | danger | neutral

    // ---- the visible clips (recomputed on filter changes only, never on scroll or hover)
    property var visibleClips: []
    property var chips: []
    // the views' model: one row per visible clip id, updated by diff (syncModel), never replaced wholesale, so a
    // library.get refresh during an ingest (new clips appended, data changed) does not rebuild every delegate
    ListModel { id: clipModel }
    function syncModel(list) {
        var n = clipModel.count, m = list.length, p = 0, q = 0
        while (p < n && p < m && clipModel.get(p).cid === list[p].id) p++
        while (q < n - p && q < m - p && clipModel.get(n - 1 - q).cid === list[m - 1 - q].id) q++
        if (p === n && p === m) return                       // same clips, same order: data bindings refresh alone
        if (p === 0 && q === 0) {                            // a different set (filter, scope): one reset
            clipModel.clear()
            clipModel.append(list.map(function (c) { return { cid: c.id } }))
            return
        }
        if (n - p - q > 0) clipModel.remove(p, n - p - q)
        var mid = list.slice(p, m - q).map(function (c) { return { cid: c.id } })
        if (p === clipModel.count) clipModel.append(mid)     // ingest: new clips at the end
        else for (var i = 0; i < mid.length; ++i) clipModel.insert(p + i, mid[i])
    }
    readonly property bool compact: !!restrictTo && restrictTo.length <= 12   // a small card: no search, no size
    function refilter() {
        var scope = restrictTo ? restrictTo : LD.nodeClips(lib, scopeNode)
        chips = LD.scopedChips(lib, scope)
        visibleClips = LD.filter(lib, scope, activeTags, query)
        syncModel(visibleClips)
        if (currentIndex >= visibleClips.length) currentIndex = visibleClips.length - 1
    }
    onLibChanged: refilter()
    onRestrictToChanged: refilter()
    onScopeNodeChanged: { refilter(); saveState() }
    onActiveTagsChanged: { refilter(); saveState() }
    onQueryChanged: refilter()
    onViewModeChanged: saveState()
    onThumbSizeChanged: saveStateLater.restart()
    onTreeShownChanged: saveState()
    Component.onCompleted: { restore(initial); refilter() }
    Timer { id: saveStateLater; interval: 400; onTriggered: root.saveState() }
    function saveState() {
        if (!_restored) return
        viewStateChanged({ view: viewMode, thumb: Math.round(thumbSize), tree: treeShown, node: scopeNode, tags: activeTags, expanded: expanded })
    }

    function clipAt(i) { return i >= 0 && i < visibleClips.length ? (lib.byId[visibleClips[i].id] || visibleClips[i]) : null }
    function current() { return clipAt(currentIndex) }
    function isSelected(id) { return sel[id] === true }
    function selectedClips() {
        var out = []
        for (var i = 0; i < visibleClips.length; ++i) if (sel[visibleClips[i].id]) out.push(lib.byId[visibleClips[i].id])
        return out
    }
    function setSelection(ids) {
        var s = ({})
        for (var i = 0; i < ids.length; ++i) s[ids[i]] = true
        sel = s; selCount = ids.length; selRev++
        selectionToApp.restart()
    }
    function selectRange(a, b) {
        var lo = Math.min(a, b), hi = Math.max(a, b), ids = []
        for (var i = lo; i <= hi; ++i) ids.push(visibleClips[i].id)
        setSelection(ids)
    }
    // click: plain = select + show in viewer; Cmd = toggle; Shift = range from the anchor
    function clickSelect(index, mods) {
        var c = clipAt(index)
        if (!c) return
        if (mods & Qt.ShiftModifier && anchorIndex >= 0) {
            selectRange(anchorIndex, index)
        } else if (mods & Qt.ControlModifier) {
            var ids = Object.keys(sel).filter(function (k) { return sel[k] })
            var at = ids.indexOf(c.id)
            if (at >= 0) ids.splice(at, 1); else ids.push(c.id)
            setSelection(ids)
            anchorIndex = index
        } else {
            setSelection([c.id])
            anchorIndex = index
            openClip(c)
        }
        currentIndex = index
        keySkim = -1
    }
    function moveCurrent(to, extend) {
        if (!visibleClips.length) return
        to = Math.max(0, Math.min(visibleClips.length - 1, to))
        if (extend) { if (anchorIndex < 0) anchorIndex = Math.max(0, currentIndex); currentIndex = to; selectRange(anchorIndex, to) }
        else { currentIndex = to; anchorIndex = to; setSelection([visibleClips[to].id]) }
        keySkim = -1
        if (!extend) openLater.restart()     // the viewer follows keyboard navigation, debounced (holding an arrow key)
        if (viewMode === "grid") grid.positionViewAtIndex(to, GridView.Contain)
        else listView.positionViewAtIndex(to, ListView.Contain)
    }
    Timer { id: openLater; interval: 180; onTriggered: { var c = root.current(); if (c) root.openClip(c) } }
    function selectAll() { setSelection(visibleClips.map(function (c) { return c.id })) }
    function takeFocus() { if (viewMode === "grid") grid.forceActiveFocus(); else listView.forceActiveFocus() }

    // the selection when the pressed clip is part of it, otherwise just that clip
    function dragClips(c) { return sel[c.id] && selCount > 1 ? selectedClips() : [c] }
    function dragStarted(ids) {
        var c = ids.length === 1 ? lib.byId[ids[0]] : null
        root.say("Dragging " + (ids.length === 1 ? (c ? c.name : "1 shot") : ids.length + " shots") + " – drop on the cut", "neutral")
    }
    function dragFinished(ids, action) {
        notice = ""
        tryCall([{ tool: "ui.end_clip_drag", args: {} }]).then(function () {}, function () {})
    }

    function flagText(c) { return c.flags.map(LD.flagWord).join(", ") }
    function badgesOf(c) {
        var b = []
        if (c.anamorphic) b.push((c.squeeze ? c.squeeze + "× " : "") + "anamorphic" + (c.anamorphicConfidence && c.anamorphicConfidence < 0.8 ? " ?" : ""))
        if (c.log && !lib.uniformLog) b.push(c.log)
        return b
    }

    // ---- tool calls
    function say(text, tone) { notice = text; noticeTone = tone || "ok"; noticeTimer.restart() }
    Timer { id: noticeTimer; interval: 5000; onTriggered: if (root.noticeTone !== "danger") root.notice = "" }
    // Tools the application does not have (yet) are remembered after the first "unknown tool" answer and skipped;
    // tryCall walks a list of {tool, args} alternatives and resolves with the first that exists.
    property var missingTools: ({})
    function isMissing(e) { return /unknown tool|not available/i.test(String(e)) }
    function tryCall(list) {
        if (!caller) return Promise.reject("no caller")
        function step(i, last) {
            while (i < list.length && (!list[i] || root.missingTools[list[i].tool])) i++
            if (i >= list.length) return Promise.reject(last || "not available")
            var t = list[i]
            return root.caller(t.tool, t.args).then(function (r) { return r }, function (e) {
                if (!root.isMissing(e)) throw e
                root.missingTools[t.tool] = true
                return step(i + 1, e)
            })
        }
        return step(0, null)
    }
    function run(tool, args, okText, failText, fallbacks) {
        if (!caller) return null
        return tryCall([{ tool: tool, args: args }].concat(fallbacks || [])).then(function (r) { if (okText) root.say(okText, "ok"); return r },
                                       function (e) { root.say(failText + ": " + e, "danger"); throw e })
    }
    function patchClips(ids, fn) {     // optimistic local update; the next library.get brings the truth
        for (var i = 0; i < ids.length; ++i) {
            var old = lib.byId[ids[i]]
            if (!old) continue
            var c = Object.assign({}, old)
            c.tags = old.tags.slice(); c.userTags = old.userTags.slice(); c.flags = old.flags.slice()
            fn(c)
            lib.byId[ids[i]] = c
        }
        clipRev++
    }
    // show in the clip viewer: library.open_clip when the application has it, else monitor.seek on the bin clip.
    // A missing tool, or a clip that is not in the bin yet, is silent: a click must never flash an error.
    function openClip(c, play) {
        if (!c) return
        clipOpened(c)
        var alt = [{ tool: "library.open_clip", args: { clipId: c.id, binId: c.binId } }]
        if (c.binId) alt.push({ tool: "monitor.seek", args: { monitor: "clip", binId: c.binId, position: 0 } })
        tryCall(alt).then(function () {
            if (play) tryCall([{ tool: "monitor.play", args: { monitor: "clip" } }]).then(function () {}, function () {})
        }, function (e) {
            if (!root.isMissing(e) && c.binId) root.say("Couldn't show " + c.name + " in the viewer; nothing changed. Try again", "danger")
        })
    }
    function startRename(c) { if (editable && c) renamingId = c.id }
    function finishRename(c, name) {
        renamingId = ""
        takeFocus()
        if (name === null || name === undefined || !name.trim().length || name === c.name) return
        var before = c.name
        patchClips([c.id], function (x) { x.name = name.trim() })
        // naming, not file management: the caption is the shot's name everywhere (library.caption_shots, actor user)
        var alt = c.binId ? [{ tool: "library.set_clip", args: { binId: c.binId, name: name.trim() } }] : []
        run(c.shot ? "library.caption_shots" : "library.rename_clip",
            c.shot ? { captions: [{ shot: c.shot, caption: name.trim() }] } : { clipId: c.id, name: name.trim() },
            "Named " + before + " “" + name.trim() + "”", "Couldn't name " + before + "; it keeps its name", alt)
            .then(function () {}, function () { patchClips([c.id], function (x) { x.name = before }) })
    }
    function rate(clips, rating) {
        if (!editable || !clips.length) return
        var ids = clips.map(function (c) { return c.id }), before = clips.map(function (c) { return c.rating })
        patchClips(ids, function (x) { x.rating = rating })
        var what = rating > 0 ? "Marked as favourite" : rating < 0 ? "Rejected" : "Cleared the rating of"
        var bins = clips.filter(function (c) { return !!c.binId }).map(function (c) { return c.binId })
        // fallback: the bin's star rating (favourite = 5, cleared = 0; a reject has no bin equivalent)
        var fb = rating >= 0 && bins.length === ids.length ? [{ tool: "library.set_clip", args: { binIds: bins, rating: rating > 0 ? 5 : 0 } }] : []
        run("library.rate_clips", { clipIds: ids, rating: rating }, what + " " + (ids.length === 1 ? clips[0].name : ids.length + " shots"),
            "Couldn't change that; nothing changed", fb).then(function () {}, function () {
                for (var i = 0; i < ids.length; ++i) { var r = before[i]; patchClips([ids[i]], function (x) { x.rating = r }) }
            })
    }
    function tag(clips, add, remove) {
        if (!editable || !clips.length) return
        var ids = clips.map(function (c) { return c.id })
        patchClips(ids, function (x) {
            for (var a = 0; a < add.length; ++a) if (x.tags.indexOf(add[a]) < 0) { x.tags.push(add[a]); x.userTags.push(add[a]); x.hay += " " + add[a] }
            x.tags = x.tags.filter(function (t) { return remove.indexOf(t) < 0 })
            x.userTags = x.userTags.filter(function (t) { return remove.indexOf(t) < 0 })
        })
        tagPop.rev++
        var words = add.length ? "Tagged " : "Removed the tag "
        run("library.tag_clips", { clipIds: ids, add: add, remove: remove },
            words + (ids.length === 1 ? clips[0].name : ids.length + " shots") + " “" + add.concat(remove).join(", ") + "”", "Couldn't change that; nothing changed",
            clips.every(function (c) { return !!c.binId })
                ? [{ tool: "library.set_clip", args: { binIds: clips.map(function (c) { return c.binId }), addTags: add, removeTags: remove } }] : [])
    }
    function reveal(clips) {
        if (!clips.length) return
        run("library.reveal", { clipIds: clips.map(function (c) { return c.id }) }, "", "Couldn't show them in the Finder")
    }
    function addSelection() { var c = current(); act("append", selCount ? selectedClips() : (c ? [c] : visibleClips.map(function (x) { return lib.byId[x.id] || x }))) }
    function addToTimeline(clips) {
        var bin = clips.filter(function (c) { return !!c.binId })
        if (!bin.length) { say("These shots aren't in the cut yet; drag them to the cut to add them", "danger"); return }
        // one undoable call: appended one after another at the end of V1, in browser order
        root.caller("sequence.append", { items: bin.map(function (c) { return { binId: c.binId } }) }).then(function () { root.say("Added " + (bin.length === 1 ? bin[0].name : bin.length + " shots") + " to the cut", "ok") },
                   function (e) { root.say("Couldn't add them to the cut; nothing changed. Try again", "danger") })
    }
    Timer {   // tell the application what is selected (context chips: "Applies to: 3 clips"), debounced
        id: selectionToApp
        interval: 150
        onTriggered: root.tryCall([{ tool: "library.select", args: { clipIds: Object.keys(root.sel).filter(function (k) { return root.sel[k] }) } }])
                         .then(function () {}, function () {})
    }

    // ---- context menu
    property var menuClips: []
    function openMenu(item, mx, my) {
        menuClips = selCount > 1 && isSelected(item.clipData.id) ? selectedClips() : [item.clipData]
        var p = item.mapToItem(root, mx, my)
        var one = menuClips.length === 1
        var r = one ? menuClips[0].rating : 0
        clipMenu.items = [
            { text: "Play in viewer", shortcut: "Space", act: "play", enabled: one },
            { text: "Add to the cut", shortcut: "E", act: "append" },
            { separator: true },
            { text: "Name this shot", shortcut: "Return", act: "rename", enabled: one && editable },
            { text: "Tag…", shortcut: "T", act: "tag", enabled: editable },
            { text: "Favourite", shortcut: "F", act: "fav", checked: one && r > 0, enabled: editable },
            { text: "Not using", shortcut: "⌫", act: "reject", checked: one && r < 0, enabled: editable },
            { text: "Clear rating", shortcut: "U", act: "unrate", enabled: editable },
            { separator: true },
            { text: "Reveal in Finder", shortcut: "⇧⌘R", act: "reveal" }
        ]
        clipMenu.popup(Math.min(p.x, root.width - clipMenu.width), Math.min(p.y, root.height - Theme.rowHeight * 4))
    }
    function act(a, clips) {
        if (!clips.length) return
        if (a === "open") openClip(clips[0])
        else if (a === "play") openClip(clips[0], true)
        else if (a === "append") addToTimeline(clips)
        else if (a === "rename") startRename(clips[0])
        else if (a === "tag") openTagger(clips)
        else if (a === "fav") rate(clips, clips.length === 1 && clips[0].rating > 0 ? 0 : 1)
        else if (a === "reject") rate(clips, -1)
        else if (a === "unrate") rate(clips, 0)
        else if (a === "reveal") reveal(clips)
    }
    function openTagger(clips) {
        if (!editable) return
        tagPop.clips = clips
        var tags = lib.collections.filter(function (c) { return !/^(camera|log|iso|wb|lens|length):/.test(c.tag) && c.tag !== "needs-attention" })
                                  .map(function (c) { return { tag: c.tag, title: c.title } })
        tagPop.tags = tags
        var it = viewMode === "grid" ? grid.currentItem : listView.currentItem
        var p = it ? it.mapToItem(root, 0, it.height) : Qt.point(Theme.margin, Theme.margin)
        tagPop.x = Math.max(0, Math.min(p.x, root.width - tagPop.width))
        tagPop.y = Math.max(0, Math.min(p.y, root.height - Theme.rowHeight * 6))
        tagPop.open()
    }
    Menu { id: clipMenu; onTriggered: (i, item) => root.act(item.act, root.menuClips) }
    TagEditor { id: tagPop; browser: root; onApply: (add, remove) => root.tag(tagPop.clips, add, remove); onClosed: root.takeFocus() }

    // ---- keyboard (shared by grid and list)
    function handleKey(e) {
        var cols = viewMode === "grid" ? Math.max(1, Math.floor(grid.width / grid.cellWidth)) : 1
        var shift = e.modifiers & Qt.ShiftModifier, cmd = e.modifiers & Qt.ControlModifier
        var cur = Math.max(0, currentIndex)
        var c = current()
        if (renamingId.length) return
        switch (e.key) {
        case Qt.Key_Left: if (viewMode === "grid") moveCurrent(currentIndex < 0 ? 0 : cur - 1, shift); else return; break
        case Qt.Key_Right: if (viewMode === "grid") moveCurrent(currentIndex < 0 ? 0 : cur + 1, shift); else return; break
        case Qt.Key_Up: moveCurrent(currentIndex < 0 ? 0 : cur - cols, shift); break
        case Qt.Key_Down: moveCurrent(currentIndex < 0 ? 0 : cur + cols, shift); break
        case Qt.Key_Home: moveCurrent(0, shift); break
        case Qt.Key_End: moveCurrent(visibleClips.length - 1, shift); break
        case Qt.Key_A: if (cmd) selectAll(); else return; break
        case Qt.Key_Space: if (c) openClip(c, true); break     // as in Final Cut Pro: show and play
        case Qt.Key_Return: case Qt.Key_Enter: startRename(c); break
        case Qt.Key_E: act("append", selCount ? selectedClips() : (c ? [c] : [])); break
        case Qt.Key_F: if (!cmd) act("fav", selCount ? selectedClips() : (c ? [c] : [])); else { search.forceActiveFocus() } break
        case Qt.Key_U: act("unrate", selCount ? selectedClips() : (c ? [c] : [])); break
        case Qt.Key_Backspace: case Qt.Key_Delete: act("reject", selCount ? selectedClips() : (c ? [c] : [])); break
        case Qt.Key_T: act("tag", selCount ? selectedClips() : (c ? [c] : [])); break
        case Qt.Key_R: if (cmd && shift) act("reveal", selCount ? selectedClips() : (c ? [c] : [])); else return; break
        case Qt.Key_Comma: if (c) keySkim = Math.max(0, (keySkim < 0 ? 0.33 : keySkim) - 1 / Math.max(2, c.stripCount)); break
        case Qt.Key_Period: if (c) keySkim = Math.min(0.999, (keySkim < 0 ? 0.33 : keySkim) + 1 / Math.max(2, c.stripCount)); break
        case Qt.Key_Escape: if (keySkim >= 0) keySkim = -1; else setSelection([]); break
        case Qt.Key_Menu:
            if (c) { var it = viewMode === "grid" ? grid.currentItem : listView.currentItem; if (it) openMenu(it, it.width / 2, it.height / 2) }
            break
        default: return
        }
        e.accepted = true
    }
    Item { id: keyCatcher }

    // ======================================================================== layout
    implicitHeight: col.implicitHeight
    ColumnLayout {
        id: col
        anchors.fill: parent
        spacing: 0
        // ---- toolbar
        RowLayout {
            visible: !root.compact
            Layout.fillWidth: true
            Layout.leftMargin: Theme.space4
            Layout.rightMargin: Theme.space4
            Layout.topMargin: Theme.space2
            Layout.bottomMargin: Theme.space2
            spacing: Theme.space3
            IconButton {
                visible: root.showTreeOption
                icon: "folder"
                checkable: true
                checked: root.narrow ? treePop.opened : root.treeShown
                tooltip: root.narrow ? "Shoots and collections" : (root.treeShown ? "Hide the sidebar" : "Show the sidebar")
                onClicked: root.narrow ? (treePop.opened ? treePop.close() : treePop.open()) : root.treeShown = !root.treeShown
            }
            UiText {   // the scope when the tree is hidden (narrow): what is being browsed
                visible: root.showTreeOption && (root.narrow || !root.treeShown)
                Layout.maximumWidth: root.width * 0.3
                role: "value"
                text: LD.nodeTitle(root.lib, root.scopeNode)
            }
            SearchField {
                id: search
                Layout.fillWidth: true
                Layout.minimumWidth: Theme.thumbWidth * 0.75
                placeholder: "Search shots and shoots"
                resultText: root.query.length ? root.visibleClips.length + (root.visibleClips.length === 1 ? " shot" : " shots") : ""
                onTextChanged: searchDebounce.restart()
                onAccepted: root.takeFocus()
                Keys.onDownPressed: root.takeFocus()
                Timer { id: searchDebounce; interval: 90; onTriggered: root.query = search.text }
            }
            Segmented {
                iconOnly: true
                model: [{ icon: "grid", tooltip: "Grid" }, { icon: "list", tooltip: "List" }]
                currentIndex: root.viewMode === "grid" ? 0 : 1
                onActivated: (i) => { root.viewMode = i === 0 ? "grid" : "list"; root.takeFocus() }
            }
            IconButton {
                icon: "plus"
                enabled: root.selCount > 0 || root.currentIndex >= 0
                tooltip: "Add to the end of the timeline"
                shortcut: "E"
                onClicked: root.addSelection()
            }
            Icon { visible: !root.narrow; name: "grid"; size: Theme.iconSize - 4; color: Theme.text3 }
            Slider {   // picture size: a bare track between a small and a large picture mark
                id: sizeSlider
                visible: !root.narrow
                Layout.preferredWidth: Theme.fieldWidth * 1.4
                HoverHandler { id: sizeHover }
                Tooltip { text: "Picture size"; shown: sizeHover.hovered && !sizeSlider.dragging }
                label: ""
                labelWidth: 0
                showField: false
                bipolar: false
                from: Theme.thumbWidth * 0.6
                to: Theme.thumbWidth * 1.6
                step: 4
                decimals: 0
                value: root.thumbSize
                defaultValue: Theme.thumbWidth
                onEdited: (v) => root.thumbSize = v
            }
            Icon { visible: !root.narrow; name: "library"; size: Theme.iconSize; color: Theme.text3 }
        }
        // ---- tag filter chips (one line, scrolls sideways when there are many)
        ListView {
            id: chipsRow
            Layout.fillWidth: true
            Layout.preferredHeight: count ? Theme.chipHeight + Theme.space3 : 0
            Layout.bottomMargin: root.compact && count ? Theme.space2 : 0
            visible: count > 0
            orientation: ListView.Horizontal
            spacing: Theme.space2
            leftMargin: Theme.space4
            rightMargin: Theme.space4
            clip: true
            boundsBehavior: Flickable.StopAtBounds
            model: root.chips
            delegate: FilterChip {
                required property var modelData
                y: Theme.space1
                text: modelData.title
                icon: LD.nodeIcon(modelData)
                count: modelData.count !== undefined ? modelData.count : modelData.clips.length
                warn: modelData.tag === "needs-attention"
                checked: root.activeTags.indexOf(modelData.tag) >= 0
                onToggled: {
                    var t = root.activeTags.slice(), at = t.indexOf(modelData.tag)
                    if (at >= 0) t.splice(at, 1); else t.push(modelData.tag)
                    root.activeTags = t
                }
            }
            // a vertical wheel / two-finger swipe scrolls the row sideways (a horizontal swipe already does)
            WheelHandler {
                acceptedDevices: PointerDevice.Mouse | PointerDevice.TouchPad
                onWheel: (ev) => {
                    if (Math.abs(ev.angleDelta.y) <= Math.abs(ev.angleDelta.x) || chipsRow.contentWidth <= chipsRow.width) { ev.accepted = false; return }
                    var d = ev.pixelDelta.y !== 0 ? ev.pixelDelta.y : ev.angleDelta.y / 2
                    chipsRow.contentX = Math.max(chipsRow.originX - chipsRow.leftMargin,
                        Math.min(chipsRow.originX + chipsRow.contentWidth + chipsRow.rightMargin - chipsRow.width, chipsRow.contentX - d))
                }
            }
            // overflow cue: the row fades out at an edge that has more chips behind it; the chevron scrolls one page
            Rectangle {
                parent: chipsRow           // not the scrolling content item
                visible: !chipsRow.atXEnd
                anchors { right: parent.right; top: parent.top; bottom: parent.bottom }
                width: Theme.space7 * 2
                gradient: Gradient { orientation: Gradient.Horizontal
                    GradientStop { position: 0; color: "transparent" }
                    GradientStop { position: 0.55; color: Theme.panel } }
                IconButton {
                    anchors { right: parent.right; rightMargin: Theme.space2; verticalCenter: parent.verticalCenter }
                    icon: "chevron-right"; tooltip: "More tags"
                    onClicked: chipsRow.flick(-Theme.thumbWidth * 8, 0)
                }
            }
            Rectangle {
                parent: chipsRow
                visible: !chipsRow.atXBeginning
                anchors { left: parent.left; top: parent.top; bottom: parent.bottom }
                width: Theme.space7
                gradient: Gradient { orientation: Gradient.Horizontal
                    GradientStop { position: 0.2; color: Theme.panel }
                    GradientStop { position: 1; color: "transparent" } }
            }
        }
        // ---- body
        Item {
            Layout.fillWidth: true
            Layout.fillHeight: root.maxBodyHeight === 0
            Layout.preferredHeight: root.maxBodyHeight === 0 ? -1 : Math.min(root.maxBodyHeight, root.contentHeightWanted())
            implicitHeight: Layout.preferredHeight
            LibraryTree {
                id: tree
                visible: root.showTreeOption && root.treeShown && !root.narrow
                width: visible ? Math.max(Theme.thumbWidth, Math.min(root.width * 0.3, Theme.thumbWidth * 1.3)) : 0
                height: parent.height
                lib: root.lib
                expanded: root.expanded
                currentNode: root.scopeNode
                onChosen: (id) => root.scopeNode = id
                onToggled: (id, open) => { var e = Object.assign({}, root.expanded); e[id] = open; root.expanded = e; root.saveState() }
            }
            Rectangle { visible: tree.visible; x: tree.width; width: Theme.borderWidth; height: parent.height; color: Theme.hairline }
            Item {
                id: clipsArea
                x: tree.visible ? tree.width + Theme.borderWidth : 0
                width: parent.width - x
                height: parent.height
                GridView {
                    id: grid
                    visible: root.viewMode === "grid"
                    anchors.fill: parent
                    anchors.leftMargin: Theme.space2
                    anchors.rightMargin: Theme.space2
                    clip: true
                    model: root.viewMode === "grid" ? clipModel : null
                    readonly property int cols: Math.max(1, Math.round(width / (root.thumbSize + Theme.space2)))
                    cellWidth: Math.floor(width / cols)
                    cellHeight: Math.round((cellWidth - 2 * Theme.space2) * 9 / 16) + Theme.space2 + Theme.rowHeight + Theme.space2
                    cacheBuffer: cellHeight * 2
                    reuseItems: true
                    boundsBehavior: Flickable.StopAtBounds   // trackpad momentum still applies; no rubber band in a dense panel
                    currentIndex: root.currentIndex
                    highlightFollowsCurrentItem: false
                    keyNavigationEnabled: false
                    activeFocusOnTab: true
                    onMovingChanged: scrollTail.restart()
                    onContentYChanged: if (!moving) scrollTail.restart()   // positionViewAtIndex, wheel steps
                    Keys.onPressed: (e) => root.handleKey(e)
                    B.ScrollBar.vertical: LibScrollBar {}
                    delegate: ClipTile {
                        width: grid.cellWidth
                        height: grid.cellHeight
                        clipData: root.clipRev >= 0 ? (root.lib.byId[cid] || ({})) : ({})
                        browser: root
                    }
                }
                ListView {
                    id: listView
                    visible: root.viewMode === "list"
                    anchors.fill: parent
                    clip: true
                    model: root.viewMode === "list" ? clipModel : null
                    reuseItems: true
                    cacheBuffer: Theme.rowHeight * 8
                    boundsBehavior: Flickable.StopAtBounds
                    currentIndex: root.currentIndex
                    highlightFollowsCurrentItem: false
                    keyNavigationEnabled: false
                    activeFocusOnTab: true
                    onMovingChanged: scrollTail.restart()
                    onContentYChanged: if (!moving) scrollTail.restart()
                    Keys.onPressed: (e) => root.handleKey(e)
                    B.ScrollBar.vertical: LibScrollBar {}
                    delegate: ClipRow {
                        width: listView.width
                        clipData: root.clipRev >= 0 ? (root.lib.byId[cid] || ({})) : ({})
                        browser: root
                    }
                }
                EmptyState {
                    anchors.centerIn: parent
                    width: Math.min(parent.width, Theme.cardMaxWidth / 2)
                    visible: root.visibleClips.length === 0 && root.lib.clips.length > 0
                    icon: "search"
                    title: "No shots match"
                    text: root.query.length ? "Nothing matches “" + root.query + "”" + (root.activeTags.length ? " with the chosen tags." : ".")
                                            : "No shot here has all of these."
                    Button { text: "Clear filters"; onClicked: { search.text = ""; root.query = ""; root.activeTags = []; root.scopeNode = "all" } }
                }
            }
        }
        // ---- footer: counts and the outcome of the last action
        Rectangle { visible: footer.visible; Layout.fillWidth: true; Layout.preferredHeight: Theme.borderWidth; color: Theme.hairline }
        RowLayout {
            id: footer
            visible: !root.restrictTo || root.selCount > 0 || root.notice.length > 0
            Layout.fillWidth: true
            Layout.preferredHeight: Theme.rowHeight
            Layout.leftMargin: Theme.space4
            Layout.rightMargin: Theme.space4
            spacing: Theme.space3
            UiText {
                role: "meta"
                text: {
                    var n = root.visibleClips.length, all = root.restrictTo ? root.restrictTo.length : root.lib.clips.length
                    var s = (n === all ? n + (n === 1 ? " shot" : " shots") : n + " of " + all + " shots")
                    if (root.lib.uniformLog) s += " · all " + root.lib.uniformLog
                    if (root.selCount > 0) s += " · " + root.selCount + " selected"
                    return s
                }
            }
            Item { Layout.fillWidth: true }
            Icon {
                visible: root.notice.length > 0 && root.noticeTone !== "neutral"
                name: root.noticeTone === "danger" ? "warning" : "check"
                size: Theme.iconSize - 2
                color: root.noticeTone === "danger" ? Theme.danger : Theme.ok
            }
            UiText {
                Layout.maximumWidth: root.width * 0.7
                role: "label"
                color: root.noticeTone === "danger" ? Theme.danger : Theme.text2
                text: root.notice
                elide: Text.ElideMiddle
                opacity: root.notice.length ? 1 : 0
                Behavior on opacity { NumberAnimation { duration: Theme.duration; easing.type: Theme.easing } }
            }
        }
    }
    function contentHeightWanted() {
        if (viewMode === "grid") return Math.ceil(visibleClips.length / grid.cols) * grid.cellHeight + Theme.space2
        return visibleClips.length * (Math.max(Theme.rowHeight * 2 - Theme.space2, Math.round(thumbSize * 9 / 16 * 0.5)) + Theme.space3)
    }

    // the tree as a pop-over in the narrow column (DESIGN.md 4)
    B.Popup {
        id: treePop
        x: Theme.space4
        y: Theme.controlHeight + Theme.space3
        width: Math.min(root.width - 2 * Theme.space4, Theme.menuWidth + Theme.space7 * 2)
        height: Math.min(root.height - y - Theme.space2, Theme.rowHeight * 16)
        padding: Theme.space2
        focus: true
        closePolicy: B.Popup.CloseOnEscape | B.Popup.CloseOnPressOutside
        background: Rectangle { color: Theme.bar; radius: Theme.radiusLarge; border.color: Theme.hairlineStrong; border.width: Theme.borderWidth }
        enter: Transition { NumberAnimation { property: "opacity"; from: 0; to: 1; duration: Theme.durationFast; easing.type: Theme.easing } }
        contentItem: LibraryTree {
            lib: root.lib
            expanded: root.expanded
            currentNode: root.scopeNode
            focus: true
            onChosen: (id) => { root.scopeNode = id; treePop.close() }
            onToggled: (id, open) => { var e = Object.assign({}, root.expanded); e[id] = open; root.expanded = e; root.saveState() }
        }
    }
}
