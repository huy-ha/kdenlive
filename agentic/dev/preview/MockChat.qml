/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick

// A pure-QML stand-in for the application's ChatController ("chat"), driven by a fixture (src/agent/README.md,
// "Fixtures"). Same properties, methods and signals; tool calls get canned answers from fixture.toolResponses.
Item {
    id: mock
    visible: false

    // ---- the chat API
    property ListModel messages: ListModel {}
    property bool busy: false
    property string busyText: ""
    property var library: ({})
    property var status: ({})
    property var context: []
    property string qmlBase: ""
    property bool agentConnected: true
    // [duet] the look (dark default), the product's name and the task board (fixture.board: {tasks, films, counts, film, openId, threads})
    property string appearance: "dark"
    property string productName: "Dailies"
    property bool keyboardFocus: false
    property QtObject board: QtObject {
        id: board
        property var tasks: []
        property var films: []
        property var counts: ({})
        property string film: ""
        property string openFilm: ""
        property string openId: ""
        property var threads: ({})
        signal changed()
        function task(id) {
            for (var i = 0; i < tasks.length; ++i) if (tasks[i].id === id) {
                var t = Object.assign({}, tasks[i], threads[id] || {})
                t.childTasks = tasks.filter(function (c) { return c.parent === id })
                return t
            }
            return {}
        }
        property var openIds: []
        function open(id) { if (id && !tasks.some(function (t) { return t.id === id })) return; openId = id || ""; if (id) openIds = openIds.filter(function (x) { return x !== id }).concat([id]) }
        function close() { closePane(openId) }
        function closePane(id) { openIds = openIds.filter(function (x) { return x !== id }); openId = openIds.length ? openIds[openIds.length - 1] : "" }
        function reply(id, text) { var th = threads[id] || { thread: [] }; th.thread = (th.thread || []).concat([{ kind: "user", text: text }]); threads[id] = th; changed(); return true }
        function markDone(id) { tasks = tasks.map(function (t) { return t.id === id ? Object.assign({}, t, { status: "done" }) : t }); changed(); return true }
        function selectFilm(f) { film = f }
        function showCut() {}
    }
    signal toolResult(string requestId, bool ok, var result, string error)
    signal messageSent(string id, string text, var attachments)
    signal filesDropped(var paths)
    signal taskCancelRequested(string taskId)
    signal cardEventEmitted(string id, string name, var data)

    // ---- preview only
    property var fixture: ({})
    property var callLog: []          // every call(): {tool, args, options}
    property int _n: 0
    property int _reply: 0

    function _id(prefix) { _n++; return prefix + "mock-" + _n }
    function _row(m) {
        return {
            id: m.id || _id(m.kind === "card" ? "k" : "m"),
            kind: m.kind || (m.card ? "card" : "agent"),
            text: m.text || "",
            card: m.card || "",
            payload: JSON.stringify(m.payload || {}),
            state: m.state || (m.card ? "live" : ""),
            ui: JSON.stringify(m.ui || {}),
            time: m.time || Date.now(),
            taskId: m.taskId || "",
            attachments: JSON.stringify(m.attachments || [])
        }
    }
    function _index(id) {
        for (var i = messages.count - 1; i >= 0; --i)
            if (messages.get(i).id === id) return i
        return -1
    }
    function later(ms, fn) {
        var t = timerComponent.createObject(mock, { interval: Math.max(1, ms) })
        t.triggered.connect(function () { fn(); t.destroy() })
        t.start()
    }
    Component { id: timerComponent; Timer { repeat: false } }

    function loadFixture(f, replace) {
        fixture = f || {}
        if (replace !== false) messages.clear()
        if (f.library) library = f.library
        if (f.status) status = f.status
        if (f.context) context = f.context
        if (f.board) {
            var b = f.board
            board.tasks = b.tasks || []; board.films = b.films || []; board.counts = b.counts || {}
            board.threads = b.threads || {}; board.film = b.film || ""; board.openId = b.openId || ""
            board.openIds = b.openIds || (b.openId ? [b.openId] : [])
        }
        if (f.productName) productName = f.productName
        if (f.busy !== undefined) { busy = !!f.busy; busyText = f.busyText || "" }
        var list = f.messages || []
        for (var i = 0; i < list.length; ++i) messages.append(_row(list[i]))
    }

    function send(text, attachments) {
        var row = _row({ kind: "user", text: text, attachments: attachments || [] })
        messages.append(row)
        messageSent(row.id, text, attachments || [])
        var replies = fixture.agentReplies || []
        if (_reply < replies.length) {
            var reply = replies[_reply++]
            _stream(typeof reply === "string" ? reply : reply.text, reply.cards || [])
        }
        return row.id
    }
    function _stream(text, cards) {
        var id = postMessage("agent", "", { state: "streaming" })
        var words = String(text).split(/(\s+)/)
        busy = true; busyText = "Thinking"
        var i = 0
        function step() {
            if (i < words.length) {
                appendText(id, words[i++] + (i < words.length ? words[i++] : ""))
                later(25, step)
            } else {
                setState(id, "done")
                for (var c = 0; c < cards.length; ++c) postCard(cards[c].card, cards[c].payload || {}, cards[c])
                busy = false; busyText = ""
            }
        }
        later(120, step)
    }
    function drop(urls) {
        var atts = []
        for (var i = 0; i < urls.length; ++i) {
            var u = String(urls[i])
            atts.push({ name: decodeURIComponent(u.substring(u.lastIndexOf("/") + 1)), url: u, kind: "file" })
        }
        messages.append(_row({ kind: "user", attachments: atts }))
        filesDropped(urls)
        postCard("ingest", { title: "Ingest", items: atts, phase: "waiting" }, { state: "pending" })
    }
    function call(tool, args, options) {
        var requestId = _id("r")
        callLog.push({ tool: tool, args: args, options: options })
        // "<tool>:step" answers calls with a step (the trim card's previous / next cut); the plain key answers the rest
        var responses = fixture.toolResponses || {}
        var canned = args && args.step !== undefined && responses[tool + ":step"] !== undefined ? responses[tool + ":step"] : responses[tool]
        if (Array.isArray(canned)) canned = canned.length > 1 ? canned.shift() : canned[0]
        canned = canned || {}
        // a few chat tools act on the mock itself, so cards that post or update cards work in the preview
        var result = canned.result || { mock: true, tool: tool }
        if (tool === "ui.card" && args) {
            if (args.op === "post") result = { id: postCard(args.card, args.payload || {}, args) }
            else if (args.op === "update") updateCard(args.id, args.payload || {}, args.state || "")
            else if (args.op === "remove") remove(args.id)
        }
        later(canned.delayMs !== undefined ? canned.delayMs : 150, function () {
            mock.toolResult(requestId, canned.ok !== false, result, canned.error || "")
        })
        return requestId
    }
    function postCard(card, payload, options) {
        options = options || {}
        var row = _row({ kind: "card", card: card, payload: payload, id: options.id, state: options.state, taskId: options.taskId, text: options.text })
        messages.append(row)
        return row.id
    }
    function updateCard(id, patch, state) {
        var i = _index(id)
        if (i < 0) return false
        var p = JSON.parse(messages.get(i).payload || "{}")
        for (var k in patch) { if (patch[k] === null) delete p[k]; else p[k] = patch[k] }
        messages.setProperty(i, "payload", JSON.stringify(p))
        if (state) messages.setProperty(i, "state", state)
        return true
    }
    function postMessage(kind, text, options) {
        options = options || {}
        var row = _row({ kind: kind || "agent", text: text, id: options.id, state: options.state, taskId: options.taskId })
        messages.append(row)
        return row.id
    }
    function appendText(id, chunk) {
        var i = _index(id)
        if (i < 0) return false
        messages.setProperty(i, "text", messages.get(i).text + chunk)
        return true
    }
    function setState(id, s) { var i = _index(id); if (i < 0) return false; messages.setProperty(i, "state", s); return true }
    function setCardUi(id, ui) {
        var i = _index(id)
        if (i < 0) return false
        var u = JSON.parse(messages.get(i).ui || "{}")
        for (var k in ui) u[k] = ui[k]
        messages.setProperty(i, "ui", JSON.stringify(u))
        return true
    }
    function message(id) {
        var i = _index(id)
        if (i < 0) return ({})
        var m = messages.get(i)
        return { id: m.id, kind: m.kind, text: m.text, card: m.card, payload: JSON.parse(m.payload), state: m.state, ui: JSON.parse(m.ui), taskId: m.taskId }
    }
    function remove(id) { var i = _index(id); if (i < 0) return false; messages.remove(i); return true }
    function clear() { messages.clear() }
    function cardEvent(id, name, data) { console.log("cardEvent", id, name, JSON.stringify(data || {})); cardEventEmitted(id, name, data || {}) }
    function cancelTask(taskId) { taskCancelRequested(taskId) }
    function refreshContext() {}
}
