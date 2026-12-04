/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
pragma Singleton
import QtQuick

// Every colour, size, font and animation time of the chat front end. Nothing else may hard-code one: the design
// system replaces this file. Dark, neutral chrome that recedes behind the picture; one accent colour.
QtObject {
    // ---- colours: surfaces (darkest = furthest back)
    readonly property color bg: "#1c1c1e"            // the chat column
    readonly property color surface: "#242426"       // header, composer, panels
    readonly property color card: "#2a2a2d"          // card body
    readonly property color cardRaised: "#323236"    // hovered rows, inputs inside cards
    readonly property color well: "#161618"          // picture wells (behind thumbnails and frames)
    readonly property color separator: "#3a3a3e"
    readonly property color border: "#38383c"
    readonly property color focusRing: "#4b8ff7"

    // ---- colours: text
    readonly property color text: "#e8e8ea"
    readonly property color textSecondary: "#a1a1a6"
    readonly property color textTertiary: "#6e6e73"
    readonly property color textOnAccent: "#ffffff"

    // ---- colours: meaning
    readonly property color accent: "#3a82f7"         // selection, primary buttons, links
    readonly property color accentSoft: "#263a5c"     // selected row background
    readonly property color userBubble: "#2f4f80"
    readonly property color success: "#34c759"
    readonly property color warning: "#ff9f0a"
    readonly property color danger: "#ff453a"
    readonly property color agent: "#bf8cff"          // agent activity (the busy pulse, task cards)
    readonly property color chip: "#303034"
    readonly property color chipText: "#c7c7cc"
    readonly property color scrim: "#99000000"        // drop overlay
    readonly property color skinLine: "#e0a070"       // vectorscope skin-tone line

    // ---- typography (the system font: San Francisco on macOS)
    readonly property string fontFamily: Qt.application.font.family
    readonly property string monoFamily: "Menlo"
    readonly property int fontSizeSmall: 11
    readonly property int fontSize: 13
    readonly property int fontSizeLarge: 15
    readonly property int fontSizeTitle: 17
    readonly property int fontWeightNormal: Font.Normal
    readonly property int fontWeightMedium: Font.Medium
    readonly property int fontWeightBold: Font.DemiBold
    readonly property real lineHeight: 1.25

    // ---- geometry (logical pixels; 4 px grid)
    readonly property int unit: 4
    readonly property int spacingTiny: 2
    readonly property int spacingSmall: 4
    readonly property int spacing: 8
    readonly property int spacingLarge: 12
    readonly property int spacingHuge: 20
    readonly property int margin: 12                  // column margins
    readonly property int radiusSmall: 4
    readonly property int radius: 8
    readonly property int radiusLarge: 12
    readonly property int controlHeight: 24
    readonly property int controlHeightLarge: 30
    readonly property int chipHeight: 20
    readonly property int headerHeight: 44
    readonly property int composerMinHeight: 36
    readonly property int composerMaxHeight: 160
    readonly property int bubbleMaxWidth: 520
    readonly property int cardMaxWidth: 760
    readonly property int thumbWidth: 160             // 16:9 thumbnail in grids
    readonly property int thumbHeight: 90
    readonly property int iconSize: 16
    readonly property int borderWidth: 1

    // ---- motion (ms)
    readonly property int durationFast: 90
    readonly property int duration: 160
    readonly property int durationSlow: 280
    readonly property int easing: Easing.OutCubic
}
