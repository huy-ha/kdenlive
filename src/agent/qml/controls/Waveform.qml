/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import ".."

// A luma waveform panel: a well with the 0 / 50 / 100 % graticule and an image of the trace computed elsewhere
// (scopes.py, a shader). The trace image is stretched to the panel; 0 % at the bottom.
Item {
    id: wf
    property url source
    property string title: "Luma"
    Accessible.role: Accessible.Graphic
    Accessible.name: "Luma waveform of the frame" + (title !== "Luma" ? " (" + title.replace("Luma · ", "") + ")" : "")
    implicitWidth: Theme.scopeSize * 2
    implicitHeight: Theme.scopeSize
    Rectangle { anchors.fill: parent; radius: Theme.radius; color: Theme.well; border.width: Theme.borderWidth; border.color: Theme.hairline }
    Image { anchors.fill: parent; anchors.margins: Theme.space2; source: wf.source; asynchronous: true; fillMode: Image.Stretch
            visible: source.toString().length > 0 }
    Repeater {
        model: [0, 25, 50, 75, 100]
        Item {
            y: Theme.space2 + (1 - modelData / 100) * (wf.height - 2 * Theme.space2)
            width: wf.width
            Rectangle { x: Theme.space2; width: parent.width - 2 * Theme.space2; height: Theme.borderWidth; color: Theme.gridLine }
            UiText { role: "meta"; x: Theme.space2; y: modelData === 100 ? 0 : -height; text: modelData; visible: modelData % 50 === 0 }
        }
    }
    UiText { role: "meta"; anchors.right: parent.right; anchors.top: parent.top; anchors.margins: Theme.space2; text: wf.title }
}
