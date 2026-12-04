/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import "../.."

// The drag source of a clip (or of the selection, when the pressed clip is selected). It is the drag.target of the
// tile's MouseArea; when that drag becomes active, Drag.Automatic starts a real (QDrag) drag that leaves this
// QQuickWidget and reaches the timeline's DropArea, which accepts the bin's mime data (src/bin/bin.cpp mimeData /
// startDrag, Timeline.qml keys ['text/producerslist']):
//   text/producerslist     bin clip ids joined by ";"   (what the timeline inserts)
//   text/dragid            a unique id per drag          (the timeline uses it to recognise a new drag)
//   text/dragpixmapheight  logical height of the image  (positions the timeline's bubble help)
// Clips that are not in the bin yet (no binId: ingest still running, or another document of the library) are dragged
// as text/uri-list of their source files, which the timeline imports (Timeline.qml keys ['text/uri-list']).
// After the drop the bin emits Core::processDragEnd so the timeline drops its temporary clip; QML cannot reach it, so
// we call the tool ui.end_clip_drag (to be added by the integrator, see the report); if it is missing nothing breaks
// except that a drag cancelled over the timeline leaves its preview until the next drag.
Item {
    id: d
    property var browser
    property var clipData: ({})
    property var ids: []
    property bool active: false              // the owner's MouseArea drag.active
    width: 1; height: 1
    visible: false

    function prepare() {
        x = 0; y = 0
        var clips = browser.dragClips(clipData)
        var bin = [], urls = []
        for (var i = 0; i < clips.length; ++i) {
            if (clips[i].binId) bin.push(clips[i].binId)
            else if (clips[i].source) urls.push(clips[i].source)
        }
        ids = clips.map(function (c) { return c.id })
        var m = {}
        if (bin.length) {
            m["text/producerslist"] = bin.join(";")
            m["text/dragid"] = "lib-" + Date.now() + "-" + Math.floor(Math.random() * 1e6)
            m["text/dragpixmapheight"] = String(Math.round(Theme.thumbHeight / 2))
        } else if (urls.length) {
            m["text/uri-list"] = urls.join("\r\n") + "\r\n"
        }
        Drag.mimeData = m
        Drag.imageSource = clipData.thumb || ""
    }

    Drag.active: active
    Drag.dragType: Drag.Automatic
    Drag.supportedActions: Qt.CopyAction
    Drag.proposedAction: Qt.CopyAction
    Drag.imageSourceSize: Qt.size(Theme.thumbWidth / 2 * (clipData.aspect || 16 / 9) / (16 / 9), Theme.thumbHeight / 2)
    Drag.hotSpot.x: Theme.thumbWidth / 4
    Drag.hotSpot.y: Theme.thumbHeight / 4
    Drag.onDragStarted: browser.dragStarted(ids)
    Drag.onDragFinished: (action) => { x = 0; y = 0; browser.dragFinished(ids, action) }
}
