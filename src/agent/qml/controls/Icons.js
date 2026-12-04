/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
.pragma library

// Original line icons on a 16 x 16 grid (SVG path syntax, stroked; drawn by Icon.qml). Simple geometric marks made
// for this project; no third-party artwork. Entries with "f:" are filled instead of stroked.
// Add an icon: draw it on the 16 grid with 1.4 px strokes, round caps, keep 1.5 px clear at the edges.

var paths = {
    // ---- card kinds (each card type has its own mark)
    "ingest":        "M8 2 V9.5 M4.8 6.5 L8 9.7 L11.2 6.5 M2.5 10 V13.5 H13.5 V10",
    "setup":         "M2.5 4 L3.7 5.2 L5.8 3 M7.5 4.2 H13.5 M2.5 8.5 L3.7 9.7 L5.8 7.5 M7.5 8.7 H13.5 M3 12.5 H5.5 M7.5 12.7 H13.5",
    "library":       "M2.5 2.5 H7 V7 H2.5 Z M9 2.5 H13.5 V7 H9 Z M2.5 9 H7 V13.5 H2.5 Z M9 9 H13.5 V13.5 H9 Z",
    "grade-options": "M2 3 H6 V6 H2 Z M7 3 H14 V6 H7 Z M2 7.5 H6 V10.5 H2 Z M7 7.5 H14 V10.5 H7 Z M2 12 H6 V14 M7 12 H14 V14",
    "color":         "M8 2.2 A5.8 5.8 0 1 0 8 13.8 A5.8 5.8 0 1 0 8 2.2 Z M8 2.2 V13.8 M8 5 L11.5 3.5 M8 8 H13.8 M8 11 L11.5 12.5",
    "trim":          "M6.5 2.5 H4 V13.5 H6.5 M9.5 2.5 H12 V13.5 H9.5 M8 1.5 V14.5",
    "audio":         "M2.5 9 V7 M5 11 V5 M7.5 13 V3 M10 10.5 V5.5 M12.5 9 V7",
    "proposal":      "M4.5 2.5 V13.5 M4.5 5.5 C4.5 8.5 11.5 7 11.5 10.5 M11.5 10.5 A1.6 1.6 0 1 0 11.5 13.7 A1.6 1.6 0 1 0 11.5 10.5 Z",
    "task":          "M8 2.5 A5.5 5.5 0 1 0 13.5 8 M8 5 V8 L10.2 9.4",
    "choice":        "M8 13.5 V9 M8 9 L3.5 4 M8 9 L12.5 4 M2.5 6.3 V3 H5.8 M13.5 6.3 V3 H10.2",
    "placeholder":   "M3 3 H13 V13 H3 Z M3 3 L13 13 M13 3 L3 13",
    // ---- interface
    "chevron-right": "M6 3.5 L10.5 8 L6 12.5",
    "chevron-down":  "M3.5 6 L8 10.5 L12.5 6",
    "chevron-left":  "M10 3.5 L5.5 8 L10 12.5",
    "close":         "M4 4 L12 12 M12 4 L4 12",
    "plus":          "M8 3 V13 M3 8 H13",
    "minus":         "M3 8 H13",
    "check":         "M3 8.5 L6.5 12 L13 4.5",
    "search":        "M7 2.8 A4.2 4.2 0 1 0 7 11.2 A4.2 4.2 0 1 0 7 2.8 Z M10.2 10.2 L13.5 13.5",
    "pin":           "M6 2.5 H10 M7 2.5 V6.5 L4.5 9 H11.5 L9 6.5 V2.5 M8 9 V14",
    "pinned":        "f:M5.5 2 H10.5 V3.2 H9.6 V6.2 L12 8.8 V9.8 H8.6 V14 H7.4 V9.8 H4 V8.8 L6.4 6.2 V3.2 H5.5 Z",
    "warning":       "M8 2.5 L14 13 H2 Z M8 6.5 V9.5 M8 11.2 V11.6",
    "info":          "M8 2.2 A5.8 5.8 0 1 0 8 13.8 A5.8 5.8 0 1 0 8 2.2 Z M8 7.2 V11.5 M8 4.8 V5.2",
    "reset":         "M3.5 8 A4.5 4.5 0 1 0 5 4.6 M3 2.8 V5.5 H5.7",
    "eyedropper":    "M10.5 2.5 L13.5 5.5 L11.8 7.2 L8.8 4.2 Z M9.8 6.2 L4 12 L3 13 M4 12 L2.8 13.2",
    "play":          "f:M5 3 L13 8 L5 13 Z",
    "pause":         "f:M4.5 3 H7 V13 H4.5 Z M9 3 H11.5 V13 H9 Z",
    "grid":          "M2.5 2.5 H6.5 V6.5 H2.5 Z M9.5 2.5 H13.5 V6.5 H9.5 Z M2.5 9.5 H6.5 V13.5 H2.5 Z M9.5 9.5 H13.5 V13.5 H9.5 Z",
    "list":          "M5.5 4 H13.5 M5.5 8 H13.5 M5.5 12 H13.5 M2.5 4 H3 M2.5 8 H3 M2.5 12 H3",
    "more":          "M3.5 8 H3.6 M8 8 H8.1 M12.4 8 H12.5",
    "copy":          "M5.5 5.5 H13 V13 H5.5 Z M3 10.5 V3 H10.5",
    "merge":         "M4 2.5 V6 C4 9 8 9 8 12 V14 M12 2.5 V6 C12 9 8 9 8 12 M6 12 L8 14 L10 12",
    "discard":       "M3 4.5 H13 M6 4.5 V2.8 H10 V4.5 M4.5 4.5 L5.2 13.5 H10.8 L11.5 4.5",
    "preview":       "M1.8 8 C4 4 12 4 14.2 8 C12 12 4 12 1.8 8 Z M8 6.2 A1.8 1.8 0 1 0 8 9.8 A1.8 1.8 0 1 0 8 6.2 Z",
    "send":          "M8 13.5 V2.5 M3.5 7 L8 2.5 L12.5 7",
    "folder":        "M2 4 H6.5 L8 5.5 H14 V13 H2 Z",
    "film":          "M2.5 3 H13.5 V13 H2.5 Z M5 3 V13 M11 3 V13 M2.5 6.3 H5 M2.5 9.7 H5 M11 6.3 H13.5 M11 9.7 H13.5",
    "attach":        "M11.5 7 L7 11.5 A2.5 2.5 0 0 1 3.5 8 L8.5 3 A1.7 1.7 0 0 1 11 5.4 L6.3 10.1 A0.8 0.8 0 0 1 5.2 9 L9.2 5",
    "sequence":      "M2 4.5 H9 M4 8 H14 M2 11.5 H11",
    "clock":         "M8 2.2 A5.8 5.8 0 1 0 8 13.8 A5.8 5.8 0 1 0 8 2.2 Z M8 4.8 V8 L10.3 9.5",
    "range":         "M2.5 3.5 V12.5 M13.5 3.5 V12.5 M4.5 8 H11.5 M6.5 6 L4.5 8 L6.5 10 M9.5 6 L11.5 8 L9.5 10",
    "tag":           "M2.5 2.5 H8 L13.5 8 L8 13.5 L2.5 8 Z M5.5 5 H5.6",
    "face":          "M8 2.2 A5.8 5.8 0 1 0 8 13.8 A5.8 5.8 0 1 0 8 2.2 Z M6 6.5 V7 M10 6.5 V7 M5.5 10 C6.8 11.5 9.2 11.5 10.5 10",
    "anamorphic":    "M1.5 4.5 H14.5 V11.5 H1.5 Z M4.5 8 H11.5 M6 6.5 L4.5 8 L6 9.5 M10 6.5 L11.5 8 L10 9.5",
    "night":         "M11.5 10.5 A5 5 0 0 1 5.5 4.5 A5 5 0 1 0 11.5 10.5 Z",
    "wheel":         "M8 2.2 A5.8 5.8 0 1 0 8 13.8 A5.8 5.8 0 1 0 8 2.2 Z M8 6.5 A1.5 1.5 0 1 0 8 9.5 A1.5 1.5 0 1 0 8 6.5 Z",
    "scope":         "M2.5 2.5 H13.5 V13.5 H2.5 Z M2.5 10 C5 10 5 5 8 5 C11 5 11 9 13.5 9",
    "sparkle":       "M8 2 L9.3 6.7 L14 8 L9.3 9.3 L8 14 L6.7 9.3 L2 8 L6.7 6.7 Z",
    "refine":        "M2.5 13.5 L9 7 M10.5 2.5 V5 M9.3 3.8 H11.8 M12.5 6.5 V8.5 M11.5 7.5 H13.5",
    "speaker":       "M2.5 6 H5 L8.5 3 V13 L5 10 H2.5 Z M11 5.5 C12.3 6.8 12.3 9.2 11 10.5",
    "mute":          "M2.5 6 H5 L8.5 3 V13 L5 10 H2.5 Z M10.5 6 L14 9.5 M14 6 L10.5 9.5",
    "drop":          "M8 2 V10 M4.8 6.8 L8 10 L11.2 6.8 M2 11 V14 H14 V11",
    "undo":          "M5 3.5 L2.5 6 L5 8.5 M2.5 6 H10 A3.5 3.5 0 0 1 10 13 H6",
    "external":      "M9.5 2.5 H13.5 V6.5 M13.5 2.5 L8 8 M11.5 9.5 V13.5 H2.5 V4.5 H6.5"
}

// A kind or name -> path; unknown names fall back to the placeholder so a missing icon is visible, not invisible.
function path(name) {
    var p = paths[name]
    if (p === undefined)
        p = paths["placeholder"]
    return p.indexOf("f:") === 0 ? p.substring(2) : p
}
function filled(name) {
    var p = paths[name]
    return p !== undefined && p.indexOf("f:") === 0
}
function names() { return Object.keys(paths) }
