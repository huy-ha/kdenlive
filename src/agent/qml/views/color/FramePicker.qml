/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import "../.."
import "../../controls"
import "../grade"

// The frame picker under the viewer: other frames of this shot and of neighbouring shots, as a small strip.
// A horizontal ListView (virtualised; trackpad momentum comes with Flickable). Click or Left / Right chooses; the
// chosen frame has the yellow selection outline. model: [{src, label, shot: "this" | "neighbour", anamorphic}]
FocusScope {
    id: fp
    property var model: []
    property int currentIndex: 0
    // the strip fills the width: the height is chosen so all thumbnails fit side by side, between a third and three
    // quarters of Theme.thumbHeight; below that the row scrolls (trackpad momentum, Left / Right) instead of shrinking
    readonly property real aspectSum: { var a = 0; for (var i = 0; i < model.length; ++i) a += aspectOf(model[i]); return a }
    readonly property real fitHeight: aspectSum > 0 ? (width - 2 * Theme.selectWidth - Theme.space2 * (model.length - 1)) / aspectSum : 0
    property real maxThumbHeight: Theme.thumbHeight
    property real thumbHeight: Math.floor(Math.max(Math.min(Theme.thumbHeight / 3, maxThumbHeight), Math.min(maxThumbHeight, fitHeight)))
    property real frameAspect: 0             // the sequence's display aspect (as the viewer frames it); 0 = from the frame
    function aspectOf(m) { return frameAspect > 0 ? Math.min(frameAspect, 2.4) : m && m.anamorphic ? 2.39 : 16 / 9 }
    property var resolve: function (u) { return u }
    property Item lut: null                  // the card's live grade: the small frames follow every change
    property var grades: null                // or one grade per frame (an option: each shot keeps its own grade)
    property string gradeIdPrefix: "framepicker:"
    signal chosen(int index)
    activeFocusOnTab: true
    implicitHeight: thumbHeight + 2 * Theme.selectWidth + Theme.space1
    visible: model.length > 1

    function choose(i) { if (i >= 0 && i < model.length && i !== currentIndex) { currentIndex = i; chosen(i) } }

    ListView {
        id: list
        anchors.fill: parent
        orientation: ListView.Horizontal
        spacing: Theme.space2
        clip: true
        model: fp.model
        currentIndex: fp.currentIndex
        boundsBehavior: Flickable.StopAtBounds
        highlightFollowsCurrentItem: false
        reuseItems: true
        cacheBuffer: 0
        leftMargin: Theme.selectWidth; rightMargin: Theme.selectWidth
        topMargin: Theme.selectWidth
        onCurrentIndexChanged: positionViewAtIndex(currentIndex, ListView.Contain)
        delegate: Item {
            required property var modelData
            required property int index
            // de-squeezed thumbs are wider: same height, aspect from the frame
            width: Math.floor(fp.thumbHeight * fp.aspectOf(modelData))
            height: fp.thumbHeight
            Rectangle {   // a hairline between this shot and the neighbours
                visible: index > 0 && fp.model[index - 1].shot !== modelData.shot
                x: -Theme.space1 - Theme.borderWidth; width: Theme.borderWidth; height: parent.height
                color: Theme.hairlineStrong
            }
            Loader {
                id: ownLut
                active: fp.grades !== null && fp.grades !== undefined
                sourceComponent: LutSource { gradeId: fp.gradeIdPrefix + index; grade: fp.grades ? fp.grades[index] : null }
            }
            FrameImage {
                anchors.fill: parent
                source: fp.resolve(modelData.src)
                aspect: parent.width / parent.height
                fill: true
                selected: index === fp.currentIndex
                // this shot's frames show only their time (they share the shot name); neighbours show the shot
                // frames of one shot say where they are in it (color-14)
                label: { if (modelData.where) return modelData.where.charAt(0).toUpperCase() + modelData.where.substring(1)
                         var l = modelData.label || ""; var i = l.lastIndexOf(" · ")
                         return modelData.shot === "this" && i >= 0 ? l.substring(i + 3) : l }
                hoverable: true
                lut: fp.grades ? (ownLut.item ? ownLut.item.lutItem : null) : fp.lut
                pixelAspect: modelData.pixelAspect || (modelData.anamorphic ? 1.6 : 1)
                onClicked: { fp.forceActiveFocus(); fp.choose(index) }
            }
        }
    }
    FocusRing { target: list; shown: fp.activeFocus }
    Keys.onLeftPressed: choose(currentIndex - 1)
    Keys.onRightPressed: choose(currentIndex + 1)
}
