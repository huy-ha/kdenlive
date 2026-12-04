/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import "../controls"

// A folded card without its content: the title bar only, as the real card last showed it (its title, meta line and
// outcome are kept in the card's ui as lastTitle / lastSubtitle / lastSummary). CardHost loads this instead of the real
// card while a card is folded, so a long conversation of finished cards scrolls without building their pictures,
// lists and scopes. Unfolding it (click, Space, Right) loads the real card, unfolded.
CardFrame {
    title: ui && ui.lastTitle ? ui.lastTitle : (payload && payload.title ? payload.title : kind)
    subtitle: ui && ui.lastSubtitle ? ui.lastSubtitle : ""
    summary: ui && ui.lastSummary ? ui.lastSummary : (payload && payload.summary ? payload.summary : "")
    expanded: false
    standInCard: true
}
