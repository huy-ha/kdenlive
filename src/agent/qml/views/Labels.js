/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
.pragma library
// Human names for card kinds, so raw identifiers ("color", "trim") never reach the UI.
var names = { "ingest": "Your footage", "setup": "Set-up", "library": "Footage", "grade-options": "Looks",
              "color": "Colour", "trim": "Trim", "audio": "Levels", "proposal": "New version", "task": "Working on it",
              "choice": "Choice" }
function cardTitle(kind, payload) {
    if (payload && payload.title) return payload.title
    if (names[kind]) return names[kind]
    return kind ? kind.charAt(0).toUpperCase() + kind.slice(1).replace(/-/g, " ") : "Card"
}
// A cut's name as the artist reads it (the same as AgentTools::cutLabel in C++): "String-out – Picnic" -> "Picnic",
// "Picnic (proposal: tighter)" -> "Picnic". VOCABULARY.md: never "string-out", never "proposal".
function cutName(name) {
    return String(name || "").replace(/^String-out\s*[\u2013-]\s*/, "").replace(/\s*\(proposal:.*\)$/, "")
        .replace(/\s*\u00b7\s*version \d+$/, "").replace(/\s*\u00b7\s*everything in order$/, "").trim()
}
