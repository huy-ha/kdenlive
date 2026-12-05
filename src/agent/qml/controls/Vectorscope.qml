/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import QtQuick.Shapes
import ".."

// A BT.709 Cb/Cr vectorscope with the skin-tone band. Angles count counter-clockwise from +Cb (right), as on a
// hardware scope; the band is Theme.skinHueCentre +- Theme.skinHueHalfWidth (113-133 deg, centre 123).
//   source   an image of the trace computed elsewhere (scopes.py, a shader), drawn over the graticule; or
//   points   [{cb, cr}] in -0.5..0.5 for a sparse plot (picked samples, a skin patch)
//   skinHue  the measured skin hue in degrees, or NaN: draws a marker and skinOffset() gives the signed distance
Item {
    Accessible.role: Accessible.Graphic
    Accessible.name: "Vectorscope of the frame, with the skin line"
    id: vs
    property url source
    property var points: []
    property real skinHue: NaN
    property real zoom: 2                      // 2x is usual for graded material (traces sit near the centre)
    implicitWidth: Theme.scopeSize
    implicitHeight: Theme.scopeSize
    readonly property real r: Math.min(width, height) / 2 - Theme.space2
    readonly property real cx: width / 2
    readonly property real cy: height / 2
    // signed degrees from the band centre: positive = towards yellow, negative = towards red / magenta
    function skinOffset(h) { var d = (h - Theme.skinHueCentre) % 360; if (d > 180) d -= 360; if (d < -180) d += 360; return d }
    function px(deg, rad) { return Qt.point(cx + rad * Math.cos(deg * Math.PI / 180), cy - rad * Math.sin(deg * Math.PI / 180)) }

    Rectangle { anchors.fill: parent; radius: Theme.radius; color: Theme.well; border.width: Theme.borderWidth; border.color: Theme.hairline }
    Shape {
        anchors.fill: parent
        preferredRendererType: Shape.CurveRenderer
        ShapePath {   // the skin band (a wedge)
            strokeColor: "transparent"
            fillColor: Theme.skinBand
            startX: vs.cx; startY: vs.cy
            PathAngleArc { centerX: vs.cx; centerY: vs.cy; radiusX: vs.r; radiusY: vs.r; moveToStart: false
                           startAngle: -(Theme.skinHueCentre + Theme.skinHueHalfWidth); sweepAngle: 2 * Theme.skinHueHalfWidth }
            PathLine { x: vs.cx; y: vs.cy }
        }
        ShapePath {   // graticule: outer circle, 50 % circle, cross
            strokeColor: Theme.gridLine; strokeWidth: Theme.borderWidth; fillColor: "transparent"
            PathAngleArc { centerX: vs.cx; centerY: vs.cy; radiusX: vs.r; radiusY: vs.r; startAngle: 0; sweepAngle: 360 }
            PathAngleArc { centerX: vs.cx; centerY: vs.cy; radiusX: vs.r / 2; radiusY: vs.r / 2; startAngle: 0; sweepAngle: 360 }
            PathMove { x: vs.cx - vs.r; y: vs.cy } PathLine { x: vs.cx + vs.r; y: vs.cy }
            PathMove { x: vs.cx; y: vs.cy - vs.r } PathLine { x: vs.cx; y: vs.cy + vs.r }
        }
        ShapePath {   // the skin line
            strokeColor: Theme.skinLine; strokeWidth: Theme.borderWidth; fillColor: "transparent"
            startX: vs.cx; startY: vs.cy
            PathLine { x: vs.px(Theme.skinHueCentre, vs.r).x; y: vs.px(Theme.skinHueCentre, vs.r).y }
        }
    }
    Image { anchors.fill: parent; anchors.margins: Theme.space2; source: vs.source; asynchronous: true; fillMode: Image.PreserveAspectFit
            visible: source.toString().length > 0; smooth: true }
    Repeater {
        model: vs.points
        Rectangle {
            readonly property real d: Math.min(1, Math.hypot(modelData.cb, modelData.cr) * 2 * vs.zoom)
            readonly property real a: Math.atan2(modelData.cr, modelData.cb) * 180 / Math.PI
            width: Theme.space1 + 1; height: width; radius: width / 2
            x: vs.px(a, d * vs.r).x - width / 2; y: vs.px(a, d * vs.r).y - height / 2
            color: Theme.scopeTrace
        }
    }
    Rectangle {   // measured skin hue marker on the rim
        visible: !isNaN(vs.skinHue)
        width: Theme.puckSize - 3; height: width; radius: width / 2
        x: vs.px(vs.skinHue, vs.r * 0.8).x - width / 2; y: vs.px(vs.skinHue, vs.r * 0.8).y - height / 2
        color: "transparent"; border.width: Theme.focusWidth; border.color: Theme.knob
    }
    UiText { role: "meta"; anchors.right: parent.right; anchors.top: parent.top; anchors.margins: Theme.space2; text: "Vec " + vs.zoom + "×" }
}
