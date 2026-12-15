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
    "choice": { "options": "array" },
    "feature-request": { "request": "string" },
    "models": { "roles": "array" },
    "export": { "jobId": "string" },
    "sound": { "take": "string" },
    "shot": { "source": "string" },
    "size": { "rows": "array" },
    "match-photo": { "phase": "string" },
    "quality-choice": { "phase": "string" }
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
                   "ingest": "ingest", "proposal": "proposal", "choice": "choice",
                   "feature-request": "feature request", "models": "models", "export": "export", "sound": "sound", "shot": "shot",
                   "size": "size", "match-photo": "reference picture",
                   "quality-choice": "quality choice" }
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

// ---- tool errors in the artist's words (README 2.9, B). Returns {text, gone, details}: gone when the error says the card's
// target no longer exists. Texts written for the agent (ids, argument names, "sequence.get lists ...") never reach the artist.
function artistError(e) {
    var s = String(e === undefined || e === null ? "" : e)
    var rules = [
        [/no clip \d+|clip \d+ (does not exist|not found)|unknown clip/i, "This shot is no longer in the cut. Nothing changed.", true],
        [/no sequence|sequence \{?[0-9a-f-]{8,}\}? does not exist|unknown sequence/i, "This cut isn't open right now. Nothing changed.", true],
        [/no such cut/i, "This cut was changed elsewhere, so it no longer exists. Nothing changed.", true],
        [/unknown proposal|proposal .* (does not exist|not found)/i, "This version isn't open right now. Nothing changed.", true],
        [/discarded/i, "This version was let go.", true],
        [/a dialog is open/i, "The classic editor is asking something; answer it, then try again. Nothing changed.", false],
        [/locked/i, "That part of the cut is locked, so nothing changed. Unlock it, then try again.", false],
        [/stopped: the document|was closed or switched/i, "Another scene was opened, so this stopped. Nothing else changed.", false],
        [/no document/i, "There's no film open yet. Nothing changed.", false],
        [/unknown tool|no such tool|not registered/i, "This version of the editor can't do that yet. Nothing changed.", false]
    ]
    // a dissolve or crossfade holds the edge (the trim tools' g4 refusals): say which, in film words; the frames go to Details
    var mix = /(?:carries a|too short for the|the) (crossfade|dissolve)\b/i.exec(s)
    if (mix && /trim|cannot|could not move|too short/i.test(s))
        return { text: "The " + mix[1].toLowerCase() + " at that cut holds this edge, so nothing changed. Shorten the "
                       + mix[1].toLowerCase() + " first, then try again.", gone: false, details: s }
    for (var i = 0; i < rules.length; ++i)
        if (rules[i][0].test(s)) return { text: rules[i][1], gone: rules[i][2], details: s }
    // a sentence that already speaks film is kept as it is; anything with a computer word, an id, a path or an argument
    // name becomes the plain three-part sentence, and the raw text goes to Details (VOCABULARY.md section 3)
    if (!artistSafe(s) || /^args\.|args\.[a-zA-Z_]+ (is required|must be)|schema/i.test(s))
        return { text: "That didn't happen; nothing changed. Try again.", gone: false, details: s }
    if (!s.length) s = "That didn't happen; nothing changed. Try again"
    s = s.charAt(0).toUpperCase() + s.slice(1)
    if (!/[.!?]$/.test(s)) s += "."
    return { text: s, gone: false, details: "" }
}

// true when a text may reach the artist as it is (the same check as AgentTools::artistSafe in C++): no computer word of
// VOCABULARY.md, no id, no path, no camera file name, no pixel size. A check, never a rewrite.
var _never = /\b(files?|folders?|paths?|documents?|projects?|kdenlive|mlt|luts?|prox(y|ies)|cache|codec|pipeline|ingest(ed)?|metadata|tokens?|tools?|sockets?|sequences?|clips?|proposals?|merge|string-out|library|subagent|ffprobe|exit code|uuid|id \d+|panels?|cards?|agents?|tasks?|injected)\b|\b[a-z]+\.[a-z_]+[a-z]\b|\.(mp4|mov|kdenlive)\b|\/Users\/|\/private\/|\/tmp\//i
var _cased = /\b[A-Z]\d{4}\b|\b\d{3,4}\s*[x\u00d7]\s*\d{3,4}\b/
function artistSafe(text) {
    var t = String(text || "")
    return !_never.test(t) && !_cased.test(t)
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
