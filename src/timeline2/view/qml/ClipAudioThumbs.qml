/*
    SPDX-FileCopyrightText: 2018 Jean-Baptiste Mardelle <jb@kdenlive.org>
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/

pragma ComponentBehavior: Bound

import QtQuick 2.15

import org.kde.kdenlive as K

Row {
    id: waveform
    required property var parentClip
    required property color audioColor
    required property real timeScale

    readonly property int maxWidth: 2048
    property int totalChunks: 0
    property bool usesOffset: false
    property int offset: -1
    // macopt waveform-zoom-debounce: chunks are laid out and painted at renderScale
    // (the timeScale of the last repaint). While zooming, the old chunks are stretched
    // by a Scale transform and repainted once when the zoom settles.
    property real renderScale: 0
    readonly property real zoomRatio: renderScale > 0 ? timeScale / renderScale : 1
    readonly property real renderWidth: waveform.width / zoomRatio
    transform: Scale { xScale: waveform.zoomRatio }
    Component.onCompleted: renderScale = timeScale

    opacity: parentClip.clipState === K.PlaylistState.Disabled ? 0.2 : 1
    anchors.fill: parent

    Timer {
        id: waveTimer
        interval: 50; running: false; repeat: false
        onTriggered: {
            if (!zoomTimer.running) { // macopt waveform-zoom-debounce: zoomTimer reloads
                waveform.processReload()
            }
        }
    }

    Timer {
        id: zoomTimer
        interval: 100; running: false; repeat: false
        onTriggered: {
            waveform.processReload()
        }
    }

    onHeightChanged: {
        waveTimer.start()
    }

    function reload(reset) {
        if (reset === 0) {
            waveform.offset = 0
            waveform.totalChunks = 0
            waveformRepeater.model = 0
        }
        waveTimer.start()
    }

    onTimeScaleChanged: {
        if (renderScale <= 0) {
            renderScale = timeScale
            processReload()
            return
        }
        zoomTimer.restart()
    }

    function processReload() {
        waveform.renderScale = waveform.timeScale
        // This is needed to make the model have the correct count.
        // Model as a property expression is not working in all cases.
        if (!waveform.visible || !K.KdenliveSettings.audiothumbnails) {
            return
        }
        var total = Math.ceil(waveform.renderWidth / waveform.maxWidth)
        var chunks = total
        var updatedOffset = 0
        if (chunks > 10) {
            // Having too many chunks causes major slowdowns. In this case, we use an offset and only allow up to 10 chunks
            waveform.usesOffset = true
            updatedOffset = Math.max(0, Math.floor(waveform.parentClip.scrollStart / waveform.maxWidth - 2))
            if (updatedOffset < waveform.offset || updatedOffset > (waveform.offset + 5) || total != waveform.totalChunks) {
                // Enforce repaint
                //waveformRepeater.model = 0
            } else {
                // All required audio thumbs chunks are already painted
                return
            }
            chunks = Math.min(10, total - updatedOffset)
        } else {
            waveform.usesOffset = false
            updatedOffset = 0
        }
        waveform.offset = updatedOffset
        waveform.totalChunks = total
        if (waveformRepeater.model === undefined || chunks !== waveformRepeater.model.length) {
            waveformRepeater.model = chunks
        }
    }
    Item {
        // Placeholder item for the offset
        width: waveform.usesOffset ? waveform.offset * waveform.maxWidth : 0
        height: waveform.height
    }

    Repeater {
        id: waveformRepeater
        K.TimelineWaveform {
            required property int index
            width: waveform.maxWidth < waveform.renderWidth ? (index + waveform.offset == waveform.totalChunks - 1 ? waveform.renderWidth % waveform.maxWidth : waveform.maxWidth) : Math.round(waveform.renderWidth)
            height: waveform.height
            channels: waveform.parentClip.audioChannels
            binId: waveform.parentClip.binId
            audioStream: waveform.parentClip.audioStream
            isOpaque: true
            scaleFactor: waveform.renderScale
            format: K.KdenliveSettings.displayallchannels
            normalize: K.KdenliveSettings.normalizechannels
            speed: waveform.parentClip.speed
            property int aWaveInPoint: Math.round((waveform.parentClip.inPoint + ((index + waveform.offset) * waveform.maxWidth / scaleFactor)) * Math.abs(waveform.parentClip.speed))
            waveInPoint: aWaveInPoint
            waveOutPoint: aWaveInPoint + Math.round(width / scaleFactor * Math.abs(waveform.parentClip.speed))
            bgColorEven: waveform.parentClip.selected ? waveform.audioColor : waveform.audioColor.darker(1.5) //K.KdenliveSettings.thumbColor1.darker(5)
            bgColorOdd: waveform.parentClip.selected ? waveform.audioColor : waveform.audioColor.darker(1.5)//K.KdenliveSettings.thumbColor2.darker(5)
            fgColorEven: waveform.parentClip.selected ? K.KdenliveSettings.thumbColor1 :  K.KdenliveSettings.thumbColor1.darker(1.5)
            fgColorOdd: waveform.parentClip.selected ? K.KdenliveSettings.thumbColor2 : K.KdenliveSettings.thumbColor2.darker(1.5)
            drawChannelNames: false //(index + waveform.offset) == 0
        }
    }
}
