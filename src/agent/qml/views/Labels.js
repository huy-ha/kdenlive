/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
.pragma library
// Human names for card kinds, so raw identifiers ("color", "trim") never reach the UI.
var names = { "ingest": "Ingest", "setup": "Set-up", "library": "Library", "grade-options": "Grade options",
              "color": "Colour", "trim": "Trim", "audio": "Audio levels", "proposal": "Proposal", "task": "Task",
              "choice": "Choice" }
function cardTitle(kind, payload) {
    if (payload && payload.title) return payload.title
    if (names[kind]) return names[kind]
    return kind ? kind.charAt(0).toUpperCase() + kind.slice(1).replace(/-/g, " ") : "Card"
}
