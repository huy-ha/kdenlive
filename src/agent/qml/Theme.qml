/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
pragma Singleton
import QtQuick

// The design tokens of the chat front end ("Inspector-dense" base, see src/agent/DESIGN.md).
// No colour, size or duration may appear as a literal anywhere else in qml/: add a token here instead.
// Sizes are logical pixels; on macOS 1 logical px = 1 pt, so a 13 px font is 13 pt on both the 2x built-in display and
// a 1x external display.
QtObject {
    id: theme

    // ======================================================================== variant (duet, DESIGN.md D1)
    // Two variants of ONE design: "dark" is the default, "light" only when the artist chooses it (chat.appearance);
    // the app never switches by itself. The picture's surround (well, pictureEdge) is neutral grey in both.
    // the chat object: the application's root context property, or (in the standalone preview, where a singleton cannot
    // see the host's ids) the one ChatView hands over at start
    property var chatRef: null
    readonly property var _chat: chatRef ? chatRef : (typeof chat !== "undefined" && chat ? chat : null)
    readonly property bool light: _chat ? _chat.appearance === "light" : false
    readonly property string variant: light ? "light" : "dark"
    readonly property string productName: _chat && _chat.productName ? _chat.productName : ""

    // ---- duet surfaces and conversation
    readonly property color page: canvas                                  // the conversation's page
    readonly property color cardSurface: panel                            // action cards
    readonly property color cardBorder: hairlineStrong
    readonly property color bubbleTheirs: light ? "#eeece8" : "#2f2e2c"   // the assistant's bubbles (left)
    readonly property color bubbleMine: light ? "#f9cdb9" : "#5a2e1f"     // the artist's bubbles (right)
    readonly property color bubbleMineText: light ? "#1f1e1d" : "#f3e7e1"
    readonly property color primaryFill: light ? "#1f1e1d" : "#ece9e5"    // the ONE primary pill of a card
    readonly property color primaryHover: light ? "#3a3836" : "#ffffff"
    readonly property color primaryText: light ? "#ffffff" : "#1c1b1a"
    readonly property color secondaryFill: light ? "#ffffff" : "transparent"
    readonly property color secondaryBorder: hairlineStrong
    readonly property color presence: "#d97757"                           // the presence mark and the floating "+" only
    readonly property color statusReady: light ? "#2f7d46" : "#6cc48a"     // "Ready for review"
    readonly property color statusNeedsYou: light ? "#9a5b12" : "#e0a95a"  // "Needs you"
    readonly property color statusWorking: light ? "#2f62b8" : "#7fa8ee"   // "Working"
    readonly property color statusDone: text3
    readonly property color newDot: light ? "#2f62b8" : "#5a9cf0"          // something new in a film or task
    function statusColor(s) {
        switch (s) {
        case "ready": return statusReady
        case "needs-you": return statusNeedsYou
        case "working": return statusWorking
        default: return statusDone
        }
    }
    readonly property color presenceDisc: light ? "#1f1e1d" : "#2b2a29"   // the round disc behind the mark
    readonly property color presenceLine: "#1c1b1a"                       // the mark's line on the terracotta
    readonly property color sidebar: light ? "#f4f2ef" : "#161514"        // the films sidebar (one step darker than the page)
    readonly property color rowSelected: light ? "#e8e5e0" : "#2b2a29"    // the selected sidebar row, the selected tab pill
    readonly property color rowHover: light ? "#efede9" : "#232221"
    readonly property color divider: light ? "#e4e1dc" : "#2a2928"        // pane dividers the artist drags
    readonly property color dividerHover: light ? "#cfcac3" : "#4a4846"
    readonly property string displayFamily: "Georgia"                     // the product's name only (a serif display face)
    readonly property int fontSizeDisplay: 18
    readonly property int tabBarHeight: 44
    readonly property int sidebarRowHeight: 30
    readonly property int threadWidth: 340
    readonly property int threadMin: 300
    readonly property int conversationMin: 460
    readonly property int dividerWidth: 5
    readonly property int radiusCard: 16             // action cards (the phone reference's 24 is too round at desktop scale)
    readonly property int radiusBubble: 18
    readonly property int radiusPill: 999            // buttons, inputs, tab bar: fully round
    readonly property int pillHeight: 32
    readonly property int sidebarWidth: 240
    readonly property int sidebarMin: 200
    readonly property int readingColumn: 720         // the conversation's centred column
    readonly property int foldWidth: 760             // the chat pane below this: one column with the pill tab bar (sidebarMin + conversation)

    // ======================================================================== colours
    // ---- surfaces, neutral grey (R = G = B) because pictures sit next to them; darkest = closest to the picture
    readonly property color well: "#111111"          // behind pictures and scopes ONLY (neutral in both variants)
    readonly property color field: light ? "#ffffff" : "#161514"         // text fields: the composer, search, numbers, names
    readonly property color track: light ? "#e4e1dc" : "#111111"         // slider grooves, progress tracks
    readonly property color canvas: light ? "#faf9f7" : "#1c1b1a"        // the chat column background
    readonly property color panel: light ? "#ffffff" : "#242322"         // card body, library body
    readonly property color panelAlt: light ? "#f4f2ef" : "#292827"      // alternate rows in tables, the user message block
    readonly property color bar: light ? "#f4f2ef" : "#2b2a29"           // card title bar, column header, composer
    readonly property int burstIdleMs: 450              // a burst of arrow-key nudges commits once after this idle
    readonly property double sessionStart: Date.now()   // cards posted before this were restored from the store
    readonly property color control: light ? "#ffffff" : "#353433"       // button, segmented track, chip fill
    readonly property color controlHover: light ? "#efede9" : "#403f3d"
    readonly property color controlPressed: light ? "#e4e1dc" : "#2b2a29"
    readonly property color controlSelected: light ? "#e8e5e0" : "#4a4846" // the selected segment
    readonly property color hairline: light ? "#e8e5e0" : "#33312f"      // separators inside a card
    readonly property color hairlineStrong: light ? "#ddd9d3" : "#403e3b" // borders of fields and cards
    readonly property color edge: "#0a0a0a"          // 1 px line under bars: the only elevation cue besides lightness
    readonly property color knob: "#d6d6d6"          // slider knobs, toggle thumbs, pucks
    readonly property color knobActive: "#ffffff"
    readonly property color knobOff: "#8a8a8a"       // neutral slider fill at rest
    readonly property color pictureEdge: "#000000"   // 1 px edge around pictures
    readonly property color scrim: "#b0000000"       // drop overlay, busy overlay
    readonly property color scrimLight: "#80000000"  // timecode plates on pictures
    readonly property color matte: "#000000"         // a picture blacked out on purpose (the steady card's "only what is lost")
    readonly property color scrimCrop: "#a0000000"   // the margin a crop removes, dimmed over the picture
    readonly property color gridLine: "#24ffffff"    // graticules and crosshairs on scopes and pads

    // ---- text
    readonly property color textPrimary: light ? "#1f1e1d" : "#ece9e5"
    readonly property color textAgent: light ? "#2a2927" : "#dedad5"     // the agent's prose: slightly softer than labels, read at length
    readonly property color text2: light ? "#5f5b55" : "#b0aba4"         // labels, secondary
    readonly property color text3: light ? "#6e6a64" : "#9a958e"         // tertiary meta, placeholders: 4.8:1 on bar, 5.6:1 on canvas (L6: at least 4.5:1)
    readonly property color textDisabled: "#565656"
    readonly property color textOnAccent: "#ffffff"
    readonly property color textOnPicture: "#f0f0f0"

    // ---- meaning (never a fill next to a picture)
    readonly property color accent: "#6d6af0"        // ONLY active controls and focus
    readonly property color accentHover: "#7d7af5"
    readonly property color accentPressed: "#5754d0"
    readonly property color accentSoft: "#2f2e55"    // highlighted item in menus
    readonly property color focusRing: "#8a88f5"
    // focus rings show only for keyboard focus (Tab / Backtab), never after a click, as on macOS
    readonly property bool keyboardFocus: typeof chat !== "undefined" && chat ? chat.keyboardFocus : true
    readonly property color select: "#f0cd3c"        // picture selection outline (yellow); nothing else is yellow
    readonly property color skimmer: "#e8532e"       // skim line and playhead on pictures (red-orange)
    readonly property color ok: "#45b56d"
    readonly property color warn: "#dba23b"          // amber: warnings, "needs attention"
    readonly property color danger: "#e0484e"
    readonly property color agentMark: "#5fb0a6"     // "the agent did this": tool lines, agent-set rows, running stripe
    readonly property color userMark: "#6d6af0"      // "you did this": the rule of your messages, rows you overrode
    readonly property color skinBand: "#38e0a070"    // vectorscope skin-tone band (fill)
    readonly property color skinLine: "#e0a070"      // its centre line, and the skin swatch outline
    readonly property color scopeTrace: "#c8d4c8"    // waveform and vectorscope traces
    readonly property color tempCold: "#4d7fd6"      // temperature / tint gradient ends (controls only, at gradientOpacity)
    readonly property color tempWarm: "#e0a050"
    readonly property color tintGreen: "#50b060"
    readonly property color tintMagenta: "#c858c8"
    readonly property color neutralMid: "#808080"
    readonly property real wheelSaturation: 0.32     // hue ring of colour wheels: muted so it does not tint the eye
    readonly property real wheelLightness: 0.45
    readonly property real skinHueCentre: 123        // degrees on a BT.709 Cb/Cr vectorscope, counter-clockwise from +Cb
    readonly property real skinHueHalfWidth: 10      // the band is 113-133 (about 115-135)
    readonly property real gradientOpacity: 0.45
    readonly property real disabledOpacity: 0.4
    readonly property real dimmedOpacity: 0.55       // superseded cards

    // card state -> stripe colour (2 px at the left of the title bar)
    function stateColor(s) {
        switch (s) {
        case "running": return agentMark
        case "pending": return text2
        case "done": return ok
        case "error": return danger
        case "interrupted": return warn
        case "superseded": return text3
        case "cancelled": return text3
        default: return "transparent"      // live
        }
    }

    // ======================================================================== type (system font: SF Pro on macOS)
    readonly property string fontFamily: Qt.application.font.family
    readonly property string monoFamily: "Menlo"
    readonly property int fontSizeMeta: 10           // tertiary meta only (timecode plates on pictures)
    readonly property int fontSizeLabel: 11          // labels, values, buttons, rows: the minimum for anything read
    readonly property int fontSizeCardTitle: 12      // card title bar
    readonly property int fontSizeBody: 13           // the conversation: your text and the agent's
    readonly property int fontSizeHeader: 13         // column header title
    readonly property int fontSizeLarge: 15
    readonly property int fontSizeTitle: 17          // empty state headline
    readonly property int fontSizeMono: 11           // tool activity lines
    readonly property int fontWeightNormal: Font.Normal
    readonly property int fontWeightMedium: Font.Medium
    readonly property int fontWeightBold: Font.DemiBold
    readonly property real lineHeight: 1.3           // conversation prose
    readonly property real labelTracking: 0.5        // uppercase section labels

    // ======================================================================== geometry (4 px grid)
    readonly property int unit: 4
    readonly property int space1: 2
    readonly property int space2: 4
    readonly property int space3: 6
    readonly property int space4: 8
    readonly property int space5: 12
    readonly property int space6: 16
    readonly property int space7: 24
    readonly property int space8: 32
    readonly property int margin: 12                 // column margins, card body padding
    readonly property int turnGap: 16                // between conversation turns
    readonly property int radiusSmall: 3             // controls
    readonly property int radius: 4                  // cards, menus, pads
    readonly property int radiusLarge: 6             // popovers, the composer
    readonly property int radiusFrame: 2             // pictures
    readonly property int borderWidth: 1
    readonly property int focusWidth: 2              // focus ring, drawn 2 px outside the control
    readonly property int focusGap: 2
    readonly property int selectWidth: 2             // yellow picture selection
    readonly property int stripeWidth: 2             // card state stripe, user message rule
    readonly property int skimWidth: 1
    readonly property int controlHeight: 22          // buttons, fields, segmented
    readonly property int controlHeightLarge: 28     // composer send, empty-state buttons
    readonly property int controlHeightSmall: 18     // nudge buttons in dense rows
    readonly property int rowHeight: 22              // key / value rows, slider rows, table rows
    readonly property int titleBarHeight: 26         // card title bar
    readonly property int chipHeight: 20
    readonly property int headerHeight: 40
    readonly property int iconSize: 14               // icons in rows and buttons
    readonly property int iconSizeLarge: 18
    readonly property int iconSizeHuge: 40           // empty states
    readonly property real iconStroke: 1.4           // stroke width on the 16-unit icon grid
    readonly property int iconGrid: 16
    readonly property int labelWidth: 84             // slider / key-value label column
    readonly property int fieldWidth: 60             // numeric field
    readonly property int knobWidth: 8
    readonly property int knobHeight: 14
    readonly property int trackHeight: 3
    readonly property int tickHeight: 7
    readonly property int toggleWidth: 28
    readonly property int toggleHeight: 16
    readonly property int padSize: 132               // temperature / tint pad (square)
    readonly property int wheelSize: 84              // colour wheel disc
    readonly property int wheelRing: 6              // hue ring thickness
    readonly property int scopeSize: 132
    readonly property int puckSize: 11
    readonly property int progressHeight: 4
    readonly property int spinnerSize: 14
    readonly property int composerMinHeight: 36
    readonly property int composerMaxHeight: 160
    readonly property int bubbleMaxWidth: 640        // reading measure of conversation prose
    readonly property int cardMaxWidth: 760          // cards of words and rows (set-up, task, proposal, audio ...)
    // cards of pictures use the column: on a 3440 px display the chat column is ~1370 px, and a picture card held at
    // 760 px left half of it empty. Their own layouts decide what grows (bigger frames, more tiles, picture beside the
    // controls); prose keeps its reading measure (bubbleMaxWidth).
    readonly property int pictureCardMaxWidth: 1600
    readonly property var pictureCards: ["grade-options", "color", "library", "trim", "ingest", "shot", "steady-crop"]
    function cardMaxWidthFor(kind) { return pictureCards.indexOf(kind) >= 0 ? pictureCardMaxWidth : cardMaxWidth }
    readonly property int narrowWidth: 480           // below this width cards use their narrow layout
    readonly property int thumbWidth: 160            // 16:9 thumbnail in library grids
    readonly property int thumbHeight: 90
    readonly property int gradeFrameMinWidth: 120    // grade-options cells: never smaller; grow when width allows
    readonly property int gradeFrameMaxWidth: 400
    readonly property int filmFrameHeight: 40        // filmstrip cells
    readonly property int menuWidth: 220
    readonly property int tooltipMaxWidth: 280
    readonly property int pinnedMax: 2
    // folded cards are drawn by a header-only stand-in (CardHost); writable only so that a measurement can compare
    property bool foldedStandIns: true

    // ======================================================================== motion (120-220 ms, ease-out, never blocking)
    // 0 with the system's Reduce Motion (chat.reduceMotion, KA-9); > 1 to capture motion frames
    property real motionScale: typeof chat !== "undefined" && chat && chat.reduceMotion === true ? 0 : 1.0
    readonly property int durationFast: Math.round(120 * motionScale)    // hover, colour, press
    readonly property int duration: Math.round(160 * motionScale)        // appear (rise + fade), selection, rotation
    readonly property int durationSlow: Math.round(220 * motionScale)    // expand / collapse by height
    readonly property int durationTooltip: 600                           // hover delay (not an animation)
    readonly property int durationSpinnerStep: 90                        // spinner tick (8 steps)
    readonly property int durationPulse: 700                             // BusyDots cycle (ambient, not a transition)
    readonly property int appearRise: 6                                  // px a card rises while it appears
    readonly property int easing: Easing.OutCubic
    readonly property int easingAmbient: Easing.InOutSine         // only for looping ambient indicators
    readonly property real fineFactor: 0.1           // Option (Alt) while dragging or scrubbing
    readonly property int coarseFactor: 10           // Shift with arrow keys
    readonly property real scrubPixelsPerStep: 2     // horizontal px per step when scrubbing a number

    // ======================================================================== legacy names (foundation contract; keep)
    readonly property color bg: canvas
    readonly property color surface: bar
    readonly property color card: panel
    readonly property color cardRaised: controlHover
    readonly property color separator: hairline
    readonly property color border: hairlineStrong
    readonly property color text: textPrimary
    readonly property color textSecondary: text2
    readonly property color textTertiary: text3
    readonly property color userBubble: panelAlt      // no bubbles: the user's block uses this with a userMark rule
    readonly property color success: ok
    readonly property color warning: warn
    readonly property color agent: agentMark
    readonly property color chip: control
    readonly property color chipText: textPrimary
    readonly property int fontSizeSmall: fontSizeLabel
    readonly property int fontSize: fontSizeBody
    readonly property int spacingTiny: space1
    readonly property int spacingSmall: space2
    readonly property int spacing: space4
    readonly property int spacingLarge: space5
    readonly property int spacingHuge: space7
}
