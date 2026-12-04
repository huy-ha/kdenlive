/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
.pragma library

// Promise-like tool calls on top of chat.call() / chat.toolResult:
//   Tools.call(chat, "grade.apply", {sequence: id, option: 2}).then(function (result) {...}, function (error) {...})
// Works with the application's ChatController and with the preview's MockChat.

var _pending = ({})
var _hooked = []

function _hook(chat) {
    if (_hooked.indexOf(chat) >= 0)
        return
    _hooked.push(chat)
    chat.toolResult.connect(function (requestId, ok, result, error) {
        var p = _pending[requestId]
        if (!p)
            return
        delete _pending[requestId]
        if (ok)
            p.resolve(result)
        else
            p.reject(error)
    })
}

function call(chat, tool, args, options) {
    _hook(chat)
    return new Promise(function (resolve, reject) {
        var id = chat.call(tool, args || ({}), options || ({}))
        if (!id) {
            reject("the call could not be started")
            return
        }
        _pending[id] = { resolve: resolve, reject: reject }
    })
}

// "grade-options" -> "GradeOptionsCard.qml"
function cardFile(kind) {
    var parts = String(kind || "placeholder").split(/[-_ ]+/)
    var name = ""
    for (var i = 0; i < parts.length; ++i)
        if (parts[i].length)
            name += parts[i].charAt(0).toUpperCase() + parts[i].slice(1)
    return name + "Card.qml"
}

// model roles may arrive as JSON strings (the preview's ListModel): always hand cards plain objects
function obj(v, fallback) {
    if (v === undefined || v === null || v === "")
        return fallback === undefined ? ({}) : fallback
    if (typeof v === "string") {
        try { return JSON.parse(v) } catch (e) { return fallback === undefined ? ({}) : fallback }
    }
    return v
}

// ---- payload check (README 2.9, D): the fields each card kind needs to work, by type.
// "a|b": one of them is enough. A payload with an "error" text is shown by the card itself (no check).
var _required = {
    "trim": { "cut": "object" },
    "color": { "frames": "array" },
    "audio": { "sequence|clips": "any" },
    "grade-options": { "options": "array" },
    "ingest": { "phase": "string" },
    "proposal": { "proposalId": "string" },
    "choice": { "options": "array" }
}
function requiredFields(kind) { return _required[kind] || ({}) }
function _typeOk(v, t) {
    if (v === undefined || v === null) return false
    if (t === "array") return Array.isArray(v)
    if (t === "object") return typeof v === "object" && !Array.isArray(v)
    if (t === "string") return typeof v === "string" && v.length > 0
    return true
}
var _kindWords = { "trim": "trim", "color": "colour", "audio": "audio levels", "grade-options": "grade options",
                   "ingest": "ingest", "proposal": "proposal", "choice": "choice" }
function payloadProblem(kind, payload, fields) {
    if (!fields) return ""
    var p = payload || {}
    if (typeof p.error === "string" && p.error.length) return ""
    for (var spec in fields) {
        var names = spec.split("|"), ok = false
        for (var i = 0; i < names.length && !ok; ++i) ok = _typeOk(p[names[i]], fields[spec])
        if (!ok)
            return "This " + (_kindWords[kind] || kind) + " card cannot be shown: its data has no " +
                   names.map(function (n) { return "“" + n + "”" }).join(" or ") + "."
    }
    return ""
}

// ---- tool errors in the artist's words (README 2.9, B). Returns {text, gone}: gone when the error says the card's
// target no longer exists. Texts written for the agent (ids, argument names, "sequence.get lists ...") never reach the artist.
function artistError(e) {
    var s = String(e === undefined || e === null ? "" : e)
    var rules = [
        [/no clip \d+|clip \d+ (does not exist|not found)|unknown clip/i, "This clip is no longer in the sequence.", true],
        [/no sequence|sequence \{?[0-9a-f-]{8,}\}? does not exist|unknown sequence/i, "This card's sequence is not in the open document.", true],
        [/no such cut/i, "This cut no longer exists: it was changed elsewhere.", true],
        [/unknown proposal|proposal .* (does not exist|not found)/i, "This proposal is not in the open document.", true],
        [/discarded/i, "This version was discarded.", true],
        [/a dialog is open/i, "A dialog is open in the editor: close it, then try again.", false],
        [/locked/i, "The track is locked: unlock it to change this clip.", false],
        [/stopped: the document|was closed or switched/i, "The document was switched, so this stopped.", false],
        [/no document/i, "No document is open.", false],
        [/unknown tool|no such tool|not registered/i, "This editor cannot do that yet.", false]
    ]
    for (var i = 0; i < rules.length; ++i)
        if (rules[i][0].test(s)) return { text: rules[i][1], gone: rules[i][2] }
    // schema and argument errors are the card's bug, not the artist's: say so plainly
    if (/^args\.|args\.[a-zA-Z_]+ (is required|must be)|schema/i.test(s)) return { text: "The card sent a request the editor did not accept (a fault in this card).", gone: false }
    // keep a plain sentence; drop internal hints in parentheses and absolute paths
    s = s.replace(/\s*\((sequence\.|see |[a-z]+\.[a-z_]+ lists)[^)]*\)/g, "").replace(/\/(?:[^\s\/]+\/)+([^\s\/]+)/g, "$1")
    if (!s.length) s = "Something went wrong"
    s = s.charAt(0).toUpperCase() + s.slice(1)
    if (!/[.!?]$/.test(s)) s += "."
    return { text: s, gone: false }
}

// C: timeline clip ids are per session. remapClipIds returns a copy of a payload with every timeline clip id in it
// (keys clipId, clipIds, outClipId, inClipId, partner, and id inside "clip" / "clips") replaced through map {old: new},
// and bin ids (keys bin, binId) through binMap (bin ids are per session as well);
// changed: the top-level keys that changed (pass them to chat.updateCard).
var _idKeys = { clipId: 1, clipIds: 1, outClipId: 1, inClipId: 1, partner: 1 }
function remapClipIds(payload, map, binMap) {
    var changed = {}
    binMap = binMap || {}
    function one(v) {
        var k = String(v)
        if (map[k] === undefined) return v
        return typeof v === "number" ? Number(map[k]) : String(map[k])
    }
    function walk(v, key, inClip) {
        if (Array.isArray(v)) {
            if (_idKeys[key]) return v.map(one)
            return v.map(function (x) { return walk(x, "", key === "clips") })
        }
        if (v && typeof v === "object") {
            var o = {}
            for (var k in v) {
                if (_idKeys[k] || (k === "id" && inClip && typeof v[k] === "number")) o[k] = Array.isArray(v[k]) ? v[k].map(one) : one(v[k])
                else if ((k === "bin" || k === "binId") && typeof v[k] !== "object" && binMap[String(v[k])] !== undefined)
                    o[k] = typeof v[k] === "number" ? Number(binMap[String(v[k])]) : binMap[String(v[k])]
                else o[k] = walk(v[k], k, k === "clip")
            }
            return o
        }
        return v
    }
    var out = {}
    for (var top in payload) {
        var pv = payload[top]
        var nv = _idKeys[top] ? (Array.isArray(pv) ? pv.map(one) : (pv !== null && typeof pv === "object" ? walk(pv, top, false) : one(pv)))
                              : walk(pv, top, top === "clip" || top === "clips")
        if (JSON.stringify(nv) !== JSON.stringify(payload[top])) changed[top] = nv
        out[top] = nv
    }
    return { payload: out, changed: changed }
}
