/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import "../.."

// The drag source of a clip (or of the selection, when the pressed clip is selected), driven by the tile's MouseArea:
// pressed(m) on press, moved(m) on every pointer move. Past the threshold it hands the drag to C++
// (chat.startClipDrag), which starts a native QDrag with the bin's own mime data (text/producerslist of bin clip ids,
// or file URLs for clips that are not in this document's bin), so the timeline takes it like a drag from the bin.
// The owner's MouseArea must set preventStealing (otherwise the GridView takes diagonal moves as a scroll). After a
// native drag the release went to the drag session, so the MouseArea is reset here when the drag ends.
QtObject {
    id: d
    property var browser
    property var clipData: ({})
    property Item area                       // the MouseArea, reset after the drag
    property bool started: false
    property real px: 0
    property real py: 0
    property var dragIds: []
    readonly property real threshold: 6

    function pressed(m) { started = false; px = m.x; py = m.y }
    // returns true once a drag has been handed over (the owner then ignores the click)
    function moved(m) {
        if (started || !area || !area.pressed) return started
        if (Math.abs(m.x - px) < threshold && Math.abs(m.y - py) < threshold) return false
        if (typeof chat === "undefined" || !chat.startClipDrag) return false
        var clips = browser.dragClips(clipData)
        var bin = [], paths = []
        for (var i = 0; i < clips.length; ++i) {
            if (clips[i].binId) bin.push(String(clips[i].binId))
            else if (clips[i].source) paths.push(clips[i].source)
        }
        // one kind per drag: bin clips when any is in this document, otherwise the files
        if (bin.length) paths = []
        if (!bin.length && !paths.length) return false
        started = true
        dragIds = clips.map(function (c) { return c.id })
        browser.dragStarted(dragIds)
        chat.startClipDrag(bin, paths, clipData.thumb || "",
                           Qt.size(Math.round(Theme.thumbWidth * 0.75), Math.round(Theme.thumbHeight * 0.75)))
        return true
    }

    property Connections _end: Connections {
        target: typeof chat !== "undefined" ? chat : null
        enabled: d.started
        function onClipDragFinished(action) {
            d.started = false
            d.browser.dragFinished(d.dragIds, action)
            // the release went to the drag session: reset the MouseArea's pressed state
            if (d.area && d.area.pressed) { d.area.enabled = false; d.area.enabled = true }
        }
    }
}
