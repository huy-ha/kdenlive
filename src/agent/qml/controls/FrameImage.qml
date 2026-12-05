/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import ".."

// A picture: decoded asynchronously at the size shown (sourceSize follows the item and the screen scale), on a well
// placeholder until it arrives, with a 1 px dark edge and 2 px corners. Pictures are never framed in colour except:
// selected -> yellow outline (Theme.select). Height follows width / aspect unless you set it.
//   source       URL (file://, image://...)
//   aspect       display aspect (width / height), default 16:9; 2.39 for de-squeezed anamorphic
//   fill         true = crop to fill (grids), false = fit with a well matte (viewers)
//   label        bottom-left plate (clip name, timecode): 10 px on a dark plate, only when it helps
//   badge        top-left plate ("1.6x", "B")
//   attention    amber "!" mark top-right (needs attention)
//   placeholder  text in the well while there is no picture ("No frame yet")
FocusScope {
    id: f
    Accessible.role: f.hoverable ? Accessible.Button : Accessible.Graphic
    Accessible.name: (f.label.length ? f.label : "Frame") + (f.badge.length ? ", " + f.badge : "") + (f.selected ? ", selected" : "")
    Accessible.onPressAction: f.clicked(null)
    property url source
    property real aspect: 16 / 9
    property bool fill: true
    property bool selected: false
    property string label: ""
    property string badge: ""
    property bool attention: false
    property string placeholder: ""
    property bool hoverable: false
    readonly property bool hovered: hover.containsMouse
    readonly property int status: img.status
    // optional live grade: a GradeLut (texture provider); the source is then a log frame shown through it
    property Item lut: null
    property real pixelAspect: 1.0
    signal clicked(var mouse)
    signal doubleClicked()
    implicitWidth: Theme.thumbWidth
    implicitHeight: Math.round(width / aspect)

    Rectangle { id: well; anchors.fill: parent; radius: Theme.radiusFrame; color: Theme.well }
    Image {
        id: img
        anchors.fill: parent
        source: f.source
        asynchronous: true
        cache: true
        smooth: true
        mipmap: false
        fillMode: f.fill ? Image.PreserveAspectCrop : Image.PreserveAspectFit
        sourceSize.width: Math.ceil(f.width * Screen.devicePixelRatio)
        sourceSize.height: Math.ceil(f.height * Screen.devicePixelRatio)
        opacity: status === Image.Ready && f.lut === null ? 1 : 0     // a log frame is never shown ungraded
        Behavior on opacity { NumberAnimation { duration: Theme.durationFast; easing.type: Theme.easing } }
        clip: true
    }
    Loader {   // the same frame through the live LUT, over the plain decode (which stays as the first picture)
        anchors.fill: parent
        active: f.lut !== null
        sourceComponent: GradedFrame {
            source: f.source
            lut: f.lut
            pixelAspect: f.pixelAspect
            fillMode: f.fill ? Image.PreserveAspectCrop : Image.PreserveAspectFit
            matte: Theme.well
            opacity: ready ? 1 : 0
        }
    }
    Column {
        anchors.centerIn: parent
        spacing: Theme.space1
        visible: img.status !== Image.Ready && f.height > Theme.iconSizeLarge * 2
        Icon { anchors.horizontalCenter: parent.horizontalCenter; name: img.status === Image.Error ? "warning" : "film"; color: Theme.text3
               size: Theme.iconSizeLarge }
        UiText { anchors.horizontalCenter: parent.horizontalCenter; role: "meta"
                 text: img.status === Image.Error ? "Picture not ready" : f.placeholder; visible: text.length > 0 }
    }
    Rectangle { anchors.fill: parent; radius: Theme.radiusFrame; color: "transparent"; border.width: Theme.borderWidth; border.color: Theme.pictureEdge }
    Rectangle {
        visible: f.badge.length > 0
        x: Theme.space1; y: Theme.space1
        width: badgeText.implicitWidth + 2 * Theme.space2; height: badgeText.implicitHeight
        radius: Theme.radiusFrame; color: Theme.scrimLight
        UiText { id: badgeText; anchors.centerIn: parent; role: "meta"; color: Theme.textOnPicture; text: f.badge }
    }
    Rectangle {
        visible: f.label.length > 0
        x: Theme.space1; anchors.bottom: parent.bottom; anchors.bottomMargin: Theme.space1
        width: Math.min(labelText.implicitWidth + 2 * Theme.space2, f.width - 2 * Theme.space1); height: labelText.implicitHeight
        radius: Theme.radiusFrame; color: Theme.scrimLight
        UiText { id: labelText; anchors.fill: parent; anchors.leftMargin: Theme.space2; anchors.rightMargin: Theme.space2
                 role: "meta"; color: Theme.textOnPicture; text: f.label }
    }
    Rectangle {
        visible: f.attention
        anchors { right: parent.right; top: parent.top; margins: Theme.space1 }
        width: Theme.iconSize; height: width; radius: Theme.radiusFrame; color: Theme.scrimLight
        Icon { anchors.centerIn: parent; name: "warning"; size: Theme.iconSize - 4; color: Theme.warn }
    }
    Rectangle {   // selection: yellow outline outside the edge
        anchors.fill: parent
        anchors.margins: -Theme.selectWidth
        radius: Theme.radiusFrame + Theme.selectWidth
        color: "transparent"
        border.width: Theme.selectWidth
        border.color: Theme.select
        opacity: f.selected ? 1 : 0
        Behavior on opacity { NumberAnimation { duration: Theme.duration; easing.type: Theme.easing } }
    }
    FocusRing { target: well; shown: f.activeFocus && !f.selected; targetRadius: Theme.radiusFrame }
    MouseArea { id: hover; anchors.fill: parent; hoverEnabled: f.hoverable; acceptedButtons: Qt.LeftButton | Qt.RightButton
                onClicked: (m) => f.clicked(m); onDoubleClicked: f.doubleClicked() }
}
