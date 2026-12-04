/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import ".."

// A square icon-only button (title-bar actions, nudges, view toggles). Always give it a tooltip: the icon alone is
// not a label. variant "quiet" by default; checkable for on/off tools (pin, grid/list).
Button {
    id: ib
    variant: "quiet"
    implicitWidth: implicitHeight
    iconColor: checked || hovered ? Theme.textPrimary : Theme.text2
}
