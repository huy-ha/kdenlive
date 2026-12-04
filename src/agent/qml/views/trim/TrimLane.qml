/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import "../.."
import "../../controls"

// One shot of a cut on the trim card's time axis: its filmstrip (a pre-extracted sprite) and, if there is one, its
// audio waveform, placed so that the cut lines up across the two lanes. The part of the media the sequence does not use
// (the handle) is dimmed; where the media ends there is only the well. The edge (where this shot meets the cut) is
// drawn as a 2 px line: yellow when the current mode moves it, grey when it stays.
// Everything is positioned by bindings on a few numbers, so a drag only changes properties (no JavaScript per frame).
Item {
    id: lane
    Accessible.role: Accessible.Graphic
    Accessible.name: (lane.side === "out" ? "Outgoing shot " : "Incoming shot ") + lane.name + (lane.handleText.length ? ", " + lane.handleText : "")
    // ---- the axis (shared by both lanes): rel frames, 0 = the cut as it was when the card opened
    property real center: 0               // rel frame at the middle of the lane
    property real ppf: 4                  // pixels per frame
    property bool animate: true           // off while dragging, so the picture follows the pointer exactly
    // ---- this shot: rel(sourceFrame) = sourceFrame + offset
    property string side: "out"           // "out": used before the edge; "in": used from the edge on
    property real offset: 0
    property real edge: 0                 // rel frame of the cut on this shot (first frame not used / first frame used)
    property bool edgeActive: true        // the current mode moves this edge
    property real mediaFrom: 0            // rel range where media exists (handles included)
    property real mediaTo: 0
    property url strip
    property real stripFrom: 0            // source frames covered by the sprite [from, to)
    property real stripTo: 0
    property url wave
    property real waveFrom: 0
    property real waveTo: 0
    property string name: ""
    property string handleText: ""        // "1s 12f of media after" ...
    property bool handleWarn: false
    readonly property int stripHeight: Theme.filmFrameHeight
    property bool reserveWave: false      // keep the waveform's room while it loads (no layout jump when it arrives)
    readonly property int waveHeight: reserveWave || wave.toString().length ? Theme.rowHeight : 0

    function xOf(rel) { return width / 2 + (rel - center) * ppf }

    implicitHeight: stripHeight + (waveHeight > 0 ? waveHeight + Theme.space1 : 0)
    clip: true

    Rectangle { anchors.fill: parent; color: Theme.well; radius: Theme.radiusFrame }
    Item {   // everything that moves with the shot
        id: shot
        width: parent.width; height: parent.height
        x: (lane.offset - lane.center) * lane.ppf
        Behavior on x { enabled: lane.animate; NumberAnimation { duration: Theme.durationSlow; easing.type: Theme.easing } }
        // in "shot" coordinates, rel r sits at width / 2 + (r - offset ... ) : place by source frame
        function sx(sourceFrame) { return lane.width / 2 + sourceFrame * lane.ppf }
        Rectangle {   // the media that exists (handles included): a slightly lighter well, so its end reads
            x: shot.sx(lane.mediaFrom - lane.offset); width: (lane.mediaTo - lane.mediaFrom) * lane.ppf
            height: lane.stripHeight; color: Theme.panelAlt
        }
        Image {
            visible: lane.strip.toString().length > 0
            x: shot.sx(lane.stripFrom); width: (lane.stripTo - lane.stripFrom) * lane.ppf
            height: lane.stripHeight
            source: lane.strip
            asynchronous: true; cache: true
            fillMode: Image.Stretch
            sourceSize.height: Math.ceil(height * Screen.devicePixelRatio)
        }
        Rectangle {   // the waveform's well (the audio of the media that exists)
            visible: lane.waveHeight > 0
            x: shot.sx(lane.mediaFrom - lane.offset); width: (lane.mediaTo - lane.mediaFrom) * lane.ppf
            y: lane.stripHeight + Theme.space1; height: lane.waveHeight
            color: Theme.panelAlt
        }
        Image {
            visible: lane.waveHeight > 0 && lane.wave.toString().length > 0
            x: shot.sx(lane.waveFrom); width: (lane.waveTo - lane.waveFrom) * lane.ppf
            y: lane.stripHeight + Theme.space1; height: lane.waveHeight
            source: lane.wave
            asynchronous: true; cache: true
            fillMode: Image.Stretch
            sourceSize.height: Math.ceil(height * Screen.devicePixelRatio)
        }
    }
    Rectangle {   // the handle: media the sequence does not use (and, outside the media, nothing)
        readonly property real ex: Math.max(0, Math.min(lane.width, lane.xOf(lane.edge)))
        x: lane.side === "out" ? ex : 0
        width: lane.side === "out" ? lane.width - ex : ex
        height: lane.height
        color: Theme.scrim
        Behavior on x { enabled: lane.animate; NumberAnimation { duration: Theme.durationSlow; easing.type: Theme.easing } }
        Behavior on width { enabled: lane.animate; NumberAnimation { duration: Theme.durationSlow; easing.type: Theme.easing } }
    }
    Rectangle {   // the edge
        x: lane.xOf(lane.edge) - width / 2
        width: Theme.focusWidth; height: lane.height
        color: lane.edgeActive ? Theme.select : Theme.text3
        Behavior on x { enabled: lane.animate; NumberAnimation { duration: Theme.durationSlow; easing.type: Theme.easing } }
    }
    Rectangle {   // clip name plate, on the used side of the lane
        x: lane.side === "out" ? Theme.space1 : lane.width - width - Theme.space1
        y: Theme.space1
        // keep clear of the edit point and its grip in the middle of the lane
        width: Math.min(nameText.implicitWidth + 2 * Theme.space2, lane.width / 2 - Theme.knobWidth - 2 * Theme.space2)
        height: nameText.implicitHeight
        visible: width > Theme.space6
        radius: Theme.radiusFrame; color: Theme.scrimLight
        UiText { id: nameText; anchors.fill: parent; anchors.leftMargin: Theme.space2; anchors.rightMargin: Theme.space2
                 role: "meta"; color: Theme.textOnPicture; text: lane.name; elide: Text.ElideRight }
    }
    Rectangle {   // how much media is left on the handle side
        visible: lane.handleText.length > 0
        x: lane.side === "out" ? lane.width - width - Theme.space1 : Theme.space1
        y: lane.stripHeight - height - Theme.space1
        width: handleLabel.implicitWidth + 2 * Theme.space2; height: handleLabel.implicitHeight
        radius: Theme.radiusFrame; color: Theme.scrimLight
        UiText { id: handleLabel; anchors.centerIn: parent; role: "meta"; text: lane.handleText
                 color: lane.handleWarn ? Theme.warn : Theme.textOnPicture }
    }
    Rectangle { anchors.fill: parent; radius: Theme.radiusFrame; color: "transparent"; border.width: Theme.borderWidth; border.color: Theme.pictureEdge }
}
