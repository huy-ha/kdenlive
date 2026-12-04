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
