/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import QtQuick.Shapes
import ".."
import "Icons.js" as Icons

// An original line icon from Icons.js, drawn as a vector at any size and scale (crisp at 1x and 2x).
//   Icon { name: "trim"; color: Theme.text2 }
// SF Symbols are not reachable from pure QML (they need NSImage through a C++ image provider); if the application
// later offers "image://sfsymbol/<name>", only this file changes.
Item {
    id: icon
    property string name: "placeholder"
    property color color: Theme.text2
    property real size: Theme.iconSize
    implicitWidth: size
    implicitHeight: size

    Shape {
        width: Theme.iconGrid
        height: Theme.iconGrid
        scale: icon.size / Theme.iconGrid
        transformOrigin: Item.TopLeft
        preferredRendererType: Shape.CurveRenderer
        ShapePath {
            readonly property bool isFilled: Icons.filled(icon.name)
            strokeColor: isFilled ? "transparent" : icon.color
            fillColor: isFilled ? icon.color : "transparent"
            strokeWidth: Theme.iconStroke
            capStyle: ShapePath.RoundCap
            joinStyle: ShapePath.RoundJoin
            PathSvg { path: Icons.path(icon.name) }
        }
    }
}
