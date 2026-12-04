/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import ".."

// A 1 px hairline. vertical: true for a column divider. strong: true between groups.
Rectangle {
    property bool vertical: false
    property bool strong: false
    implicitWidth: vertical ? Theme.borderWidth : 1
    implicitHeight: vertical ? 1 : Theme.borderWidth
    color: strong ? Theme.hairlineStrong : Theme.hairline
}
