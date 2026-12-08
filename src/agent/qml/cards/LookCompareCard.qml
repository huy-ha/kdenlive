/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import QtQuick.Layouts
import ".."
import "../controls"
import "../views/grade"
import org.kde.kdenlive.scrub 1.0

// The look compare view (README 16): a few looks at exactly the same informative frames, at full quality.
//   1-9 (or a click on a row) show a look; Left / Right change the moment; Up / Down the look; hold B for the
//   technical base (before); G side by side; Z 100 % (drag to pan: every look pans together); Return uses the shown
//   look (grade.apply_option: the artist's act, one undo step). Each look's two lines: how it feels, what is
//   technically different (measured by grade.compare and stored with the options); the recommended look is marked.
// Pictures: each look is a LUT on the frame (GradeService and shaders/lut3d.frag); the small cached frame shows at
// once and the full-quality frame (decoded once from the camera original) replaces it in place; the look's glow and
// grain are drawn by shaders/lookfx.frag (as the export will have them).
// payload (grade.compare -> grade.options card "look-compare"):
//   options [{id, letter, name, kind, look, grades {clip: grade}, feel?, technical?, spatial?}], clips, target, sequence,
//   frames [{clip, time_s, role, why, small (url), full? (url), fullWidth?, fullHeight?, pixelAspect, name}],
//   frameBase {clip: grade}, recommended?, recommendedWhy?, linesPending?, applied? {option}
CardFrame {
    id: card
    title: payload.title || "Compare looks"
    subtitle: lcOpts.length + " looks at the same " + lcFrames.length + " moments" + (lcTarget.label ? " · for " + lcTarget.label : "")
    summary: lcAppliedId.length ? "Using " + lcNameOf(lcAppliedId) : ""
    requiredFields: ({ "options": "array", "frames": "array" })

    // ---------------------------------------------------------------- data
    readonly property var lcOpts: payload.options || []
    readonly property var lcFrames: payload.frames || []
    readonly property var lcTarget: payload.target || ({})
    readonly property string lcRecommended: payload.recommended || ""
    readonly property bool lcLinesPending: payload.linesPending === true
    readonly property string lcPayloadApplied: payload.applied && payload.applied.option ? String(payload.applied.option) : ""
    property bool lcAppliedStale: false
    readonly property string lcAppliedId: lcAppliedStale || targetGone ? "" : lcPayloadApplied
    property string lcApplying: ""
    property string lcMessage: ""
    property string lcMessageTone: ""

    // ---------------------------------------------------------------- view state (kept in ui)
    property int lcChoice: ui && ui.choice !== undefined ? ui.choice : -1      // -1 until the recommended one is known
    readonly property int lcShown: lcChoice >= 0 ? Math.min(lcChoice, lcOpts.length - 1) : Math.max(0, lcIndexOf(lcRecommended))
    property int lcShot: ui && ui.shot !== undefined ? Math.min(ui.shot, Math.max(0, lcFrames.length - 1)) : 0
    property bool lcGrid: ui && ui.grid === true
    property bool lcZoom: false
    property bool lcBefore: false
    property real lcPanX: 0.5
    property real lcPanY: 0.5
    readonly property int lcBaseIndex: Math.max(0, lcIndexOfKind("technical"))
    readonly property var lcFrame: lcFrames[lcShot] || ({})
    // [scrub] the take of the shown moment, scrubbable (README "Scrubbing"): -1 = at the picked moment (cached / full frame)
    property real lcScrubT: -1
    readonly property bool lcScrubbing: lcScrubT >= 0 && lcScrubEngine.ready && lcScrubEngine.frameCount > 0
    onLcShotChanged: lcScrubT = -1
    function lcScrubTo(t) {
        if (!(lcFrame.path || "").length) return
        lcScrubT = Math.max(0, t)
        lcScrubEngine.seconds = lcScrubT
    }
    function lcScrubStep(frames) { lcScrubTo((lcScrubT >= 0 ? lcScrubT : (lcFrame.time_s || 0)) + frames / Math.max(1, lcScrubEngine.fps || 24)) }
    readonly property Item lcScrub: lcScrubEngine   // checks
    ScrubSource {
        id: lcScrubEngine
        objectName: "lookScrubEngine"
        source: card.lcFrame.path || ""
        exactWidth: 1920
    }

    // ---------------------------------------------------------------- timings (tests and the report)
    property double lcOpenedAt: 0
    property double lcFirstPictureMs: -1
    property double lcFullMs: -1
    property double lcLastSwitchMs: -1
    property double _lcSwitchT0: 0
    property bool lcSwitchLutReady: true
    // the interface never stalls while the full-quality frames decode: the longest gap between ticks of a 16 ms timer
    // in the first 4 s after opening (a stall of the GUI thread shows as a long gap)
    property double lcMaxGapMs: 0
    property double _lcTick: 0
    Timer {
        interval: 16; repeat: true
        running: card.lcOpenedAt > 0 && card._lcTick - card.lcOpenedAt < 4000 && !card.restored
        onTriggered: { var n = Date.now(); if (card._lcTick > 0) card.lcMaxGapMs = Math.max(card.lcMaxGapMs, n - card._lcTick); card._lcTick = n }
    }

    function lcIndexOf(id) { for (var i = 0; i < lcOpts.length; ++i) if (String(lcOpts[i].id) === String(id)) return i; return -1 }
    function lcIndexOfKind(k) { for (var i = 0; i < lcOpts.length; ++i) if (lcOpts[i].kind === k) return i; return -1 }
    function lcNameOf(id) { var i = lcIndexOf(id); return i >= 0 ? lcOpts[i].name : "" }
    function lcSpatialOf(o) { return o && o.spatial ? o.spatial : ({}) }
    function lcUrl(u) { if (!u) return ""; u = String(u); return u.indexOf("://") > 0 ? u : "file://" + u }
    function lcGradeOf(o, clip) {
        if (o.grades && o.grades[clip]) return o.grades[clip]
        var b = (payload.frameBase && payload.frameBase[clip]) ? payload.frameBase[clip] : {}
        var g = JSON.parse(JSON.stringify(b))
        if (o.look && o.look.name) { g.version = 2; g.look = o.look }
        return g
    }

    // ---------------------------------------------------------------- one LUT per (look, shot clip), baked up front
    Component { id: lcLutComp; LutSource { } }
    property var _lcSources: ({})
    property var lcLutMap: ({})
    Item { id: lcLutHolder; width: 0; height: 0 }
    // the look and moment shown first are baked first (the first picture in well under a second); every other table
    // follows as soon as it is on screen, so switching never waits for a bake
    property bool _lcWarm: false
    onLcFirstPictureMsChanged: if (lcFirstPictureMs >= 0 && !_lcWarm) { _lcWarm = true; Qt.callLater(lcSyncLuts) }
    Timer { interval: 1500; running: !card._lcWarm; onTriggered: { card._lcWarm = true; card.lcSyncLuts() } }
    function lcSyncLuts() {
        var used = {}, m = {}, clips = {}
        for (var f = 0; f < lcFrames.length; ++f) clips[lcFrames[f].clip] = true
        for (var r = 0; r < lcOpts.length; ++r) {
            var o = lcOpts[r]
            for (var clip in clips) {
                if (!_lcWarm && !(r === lcShown && clip === lcFrame.clip) && !_lcSources[o.id + "|" + clip]) continue
                var key = o.id + "|" + clip, gr = lcGradeOf(o, clip)
                var s = _lcSources[key]
                if (!s) s = lcLutComp.createObject(lcLutHolder, { gradeId: card.cardId + ":cmp:" + key, grade: gr })
                else if (JSON.stringify(gr) !== JSON.stringify(s.grade)) s.grade = gr
                if (!s) continue
                used[key] = s
                m[key] = s.lutItem
            }
        }
        for (var k in _lcSources) if (!used[k]) _lcSources[k].destroy()
        _lcSources = used
        lcLutMap = m
    }
    function lcLut(r, clip) { var o = lcOpts[r]; return o ? (lcLutMap[o.id + "|" + clip] || null) : null }
    onLcOptsChanged: Qt.callLater(lcSyncLuts)
    onLcFramesChanged: Qt.callLater(lcSyncLuts)

    // ---------------------------------------------------------------- actions
    function lcShow(i) {
        if (i < 0 || i >= lcOpts.length || i === lcShown) return
        _lcSwitchT0 = Date.now()
        var l = lcLut(i, lcFrame.clip)
        lcSwitchLutReady = l !== null && l.size > 1
        lcChoice = i
        saveUi({ choice: i })
    }
    function lcGoShot(d) {
        if (!lcFrames.length) return
        lcShot = (lcShot + d + lcFrames.length) % lcFrames.length
        saveUi({ shot: lcShot })
    }
    function lcToggleGrid() { lcGrid = !lcGrid; saveUi({ grid: lcGrid }) }
    function lcToggleZoom() { lcZoom = !lcZoom; lcPanX = 0.5; lcPanY = 0.5 }
    function lcUse(i) {
        var o = lcOpts[i]
        if (!o || !interactive || lcApplying.length || o.id === lcAppliedId) return
        lcApplying = o.id
        lcMessage = ""; lcMessageTone = ""
        var args = { option: String(o.id), card: cardId }
        if (lcTarget.kind === "proposal" && lcTarget.id) args.proposalId = String(lcTarget.id)
        else if (lcTarget.id) args.sequence = String(lcTarget.id)
        call("grade.apply_option", args).then(function (res) {
            lcApplying = ""
            lcAppliedStale = false
            lcMessage = "Using " + o.name + (lcTarget.label ? " on " + lcTarget.label : "") + (res && res.clips ? " (" + res.clips + " shots)." : ".")
            lcMessageTone = "ok"
            emitEvent("selected", { option: o.id, name: o.name, recommended: o.id === lcRecommended })
        }, function (err) {
            lcApplying = ""
            lcMessage = artistError(err, "Could not use " + o.name + "; nothing was changed")
            lcMessageTone = "error"
        })
    }
    // the truth (README 2.9): after an undo or any change, the shots either still carry the chosen look or not
    targetClipIds: []
    onTargetUpdated: function (change) { lcCheckApplied() }
    function lcCheckApplied() {
        if (!lcPayloadApplied.length) { lcAppliedStale = false; return }
        var o = lcOpts[lcIndexOf(lcPayloadApplied)]
        var ids = []
        var cl = payload.clips || []
        for (var i = 0; i < cl.length; ++i) ids = ids.concat(cl[i].clipIds || [])
        if (!o || !ids.length) return
        backgroundCall("grade.get", { sequence: String(lcTarget.sequence || payload.sequence || ""), clipIds: ids }).then(function (r) {
            // a built-in look is known by its name, a film look (README 17) by its version's file
            var want = lcLookKey(o.look)
            var gs = (r && r.grades) || [], carry = gs.length > 0
            for (var j = 0; j < gs.length; ++j) {
                var lk = gs[j].grade ? lcLookKey(gs[j].grade.look) : ""
                if (lk !== want) carry = false
            }
            var was = lcAppliedStale
            lcAppliedStale = !carry
            // [lookwords] an undo took the film look away: it is no longer kept because of that use
            if (!was && !carry && o.look && o.look.file) {
                var slug = String(o.look.file).split("/").slice(-2)[0]
                backgroundCall("looks.keep", { look: slug, release: true })
            } else if (was && carry && o.look && o.look.file) {
                // a redo put it back: kept again, as when it was chosen
                var parts = String(o.look.file).split("/")
                backgroundCall("looks.keep", { look: parts[parts.length - 2], version: parseInt(parts[parts.length - 1].slice(1)), by_use: true })
            }
        }, function () { lcAppliedStale = true })
    }
    function lcLookKey(l) { return l ? String(l.name || l.file || "") : "" }

    Component.onCompleted: {
        lcOpenedAt = Date.now()
        lcSyncLuts()
        if (restored) Qt.callLater(lcCheckApplied)
    }

    // switching time: from the key to the next frame on screen
    Connections {
        target: card.Window.window
        ignoreUnknownSignals: true
        function onAfterRendering() {
            if (card._lcSwitchT0 > 0) { card.lcLastSwitchMs = Date.now() - card._lcSwitchT0; card._lcSwitchT0 = 0 }
        }
    }

    // ---------------------------------------------------------------- the keys
    Item {
        id: lcKeys
        objectName: "lookCompareKeys"
        width: parent.width
        implicitHeight: lcColumn.implicitHeight
        activeFocusOnTab: true
        readonly property bool takesKeys: true
        readonly property bool takesLetters: true
        Accessible.role: Accessible.Grouping
        Accessible.name: "Compare looks. Keys: 1 to 9 show a look, Left and Right change the moment, hold B for the base, G side by side, Z 100 percent, Return uses the shown look"
        Keys.onPressed: (e) => {
            if (e.key >= Qt.Key_1 && e.key <= Qt.Key_9 && !(e.modifiers & ~Qt.KeypadModifier)) card.lcShow(e.key - Qt.Key_1)
            else if (e.key === Qt.Key_Left) card.lcGoShot(-1)
            else if (e.key === Qt.Key_Right) card.lcGoShot(1)
            else if (e.key === Qt.Key_Comma) card.lcScrubStep((e.modifiers & Qt.ShiftModifier) ? -24 : -1)   // [scrub] a frame / a second
            else if (e.key === Qt.Key_Period) card.lcScrubStep((e.modifiers & Qt.ShiftModifier) ? 24 : 1)
            else if (e.key === Qt.Key_M) card.lcScrubT = -1                                                    // back to the moment
            else if (e.key === Qt.Key_Up) card.lcShow(Math.max(0, card.lcShown - 1))
            else if (e.key === Qt.Key_Down) card.lcShow(Math.min(card.lcOpts.length - 1, card.lcShown + 1))
            else if (e.key === Qt.Key_B && !e.modifiers) { if (!e.isAutoRepeat) card.lcBefore = true }
            else if (e.key === Qt.Key_G && !e.modifiers) card.lcToggleGrid()
            else if (e.key === Qt.Key_Z && !e.modifiers) card.lcToggleZoom()
            else if (e.key === Qt.Key_Return || e.key === Qt.Key_Enter) card.lcUse(card.lcShown)
            else if (e.key === Qt.Key_Escape && (card.lcZoom || card.lcGrid)) { if (card.lcZoom) card.lcToggleZoom(); else card.lcToggleGrid() }
            else { e.accepted = false; return }
            e.accepted = true
        }
        Keys.onReleased: (e) => {
            if (e.key === Qt.Key_B && !e.isAutoRepeat) { card.lcBefore = false; e.accepted = true }
            else e.accepted = false
        }
        FocusRing { target: lcKeys; shown: lcKeys.activeFocus && Theme.keyboardFocus }

        ColumnLayout {
            id: lcColumn
            width: parent.width
            spacing: Theme.space4

            // -------------------------------------------------------- the picture (one look, or all side by side)
            Item {
                id: lcStage
                objectName: "lookCompareStage"
                Layout.fillWidth: true
                // fixed height: switching look, moment or mode never moves anything below
                Layout.preferredHeight: Math.round(Math.min(card.narrow ? 200 : 240, width / Math.max(1, payload.frameAspect || 16 / 9)))
                clip: true
                Rectangle { anchors.fill: parent; color: Theme.well }

                LookPicture {
                    id: lcMain
                    objectName: "lookComparePicture"
                    anchors.fill: parent
                    visible: !card.lcGrid
                    frame: card.lcFrame
                    option: card.lcOpts[card.lcBefore ? card.lcBaseIndex : card.lcShown] || ({})
                    lut: card.lcLut(card.lcBefore ? card.lcBaseIndex : card.lcShown, card.lcFrame.clip || "")
                    exposure: card.lcGradeOf(option, card.lcFrame.clip || "").exposure || 0   // [recipe]
                    zoom: card.lcZoom
                    panX: card.lcPanX
                    panY: card.lcPanY
                    active: card.inView
                    scrubEngine: lcScrubEngine
                    scrubbing: card.lcScrubbing
                    onReadyChanged: if (ready && card.lcFirstPictureMs < 0 && card.lcOpenedAt > 0) card.lcFirstPictureMs = Date.now() - card.lcOpenedAt
                    onFullReadyChanged: if (fullReady && card.lcFullMs < 0 && card.lcOpenedAt > 0) card.lcFullMs = Date.now() - card.lcOpenedAt
                }

                GridLayout {
                    id: lcGridView
                    objectName: "lookCompareGrid"
                    anchors.fill: parent
                    visible: card.lcGrid
                    columns: card.lcOpts.length <= 4 ? 2 : card.lcOpts.length <= 6 ? 3 : 4
                    rowSpacing: 2
                    columnSpacing: 2
                    Repeater {
                        model: card.lcGrid ? card.lcOpts.length : 0
                        delegate: Item {
                            required property int index
                            Layout.fillWidth: true
                            Layout.fillHeight: true
                            LookPicture {
                                anchors.fill: parent
                                frame: card.lcFrame
                                option: card.lcOpts[card.lcBefore ? card.lcBaseIndex : index] || ({})
                                lut: card.lcLut(card.lcBefore ? card.lcBaseIndex : index, card.lcFrame.clip || "")
                                exposure: card.lcGradeOf(option, card.lcFrame.clip || "").exposure || 0   // [recipe]
                                zoom: card.lcZoom
                                panX: card.lcPanX
                                panY: card.lcPanY
                                active: card.inView
                                scrubEngine: lcScrubEngine
                                scrubbing: card.lcScrubbing
                            }
                            Rectangle {
                                anchors.fill: parent
                                color: "transparent"
                                border.width: index === card.lcShown ? Theme.selectWidth : 0
                                border.color: Theme.select
                            }
                            Rectangle {
                                x: 4; y: 4
                                width: cellLabel.implicitWidth + 8; height: cellLabel.implicitHeight + 4
                                radius: Theme.radiusSmall
                                color: Theme.scrimLight
                                UiText {
                                    id: cellLabel
                                    anchors.centerIn: parent
                                    role: "meta"
                                    color: Theme.textOnPicture
                                    text: (index + 1) + " · " + (card.lcOpts[index] ? card.lcOpts[index].name : "")
                                          + (card.lcOpts[index] && card.lcOpts[index].id === card.lcRecommended ? " ★" : "")
                                }
                            }
                            MouseArea {
                                anchors.fill: parent
                                enabled: !card.lcZoom
                                onClicked: { lcKeys.forceActiveFocus(); card.lcShow(index) }
                                onDoubleClicked: { card.lcShow(index); card.lcToggleGrid() }
                            }
                        }
                    }
                }

                // drag to pan at 100 %: one position for every look
                MouseArea {
                    anchors.fill: parent
                    enabled: card.lcZoom
                    cursorShape: pressed ? Qt.ClosedHandCursor : Qt.OpenHandCursor
                    property real sx: 0
                    property real sy: 0
                    property real px: 0
                    property real py: 0
                    onPressed: (m) => { lcKeys.forceActiveFocus(); sx = m.x; sy = m.y; px = card.lcPanX; py = card.lcPanY }
                    onPositionChanged: (m) => {
                        var ow = Math.max(1, lcMain.overflowX), oh = Math.max(1, lcMain.overflowY)
                        card.lcPanX = Math.max(0, Math.min(1, px - (m.x - sx) / ow))
                        card.lcPanY = Math.max(0, Math.min(1, py - (m.y - sy) / oh))
                    }
                }
                MouseArea {
                    anchors.fill: parent
                    enabled: !card.lcZoom && !card.lcGrid
                    onClicked: lcKeys.forceActiveFocus()
                    onDoubleClicked: card.lcToggleZoom()
                }

                // what is shown: look name (or Before) and the moment's role, on plates over the picture
                Rectangle {
                    visible: !card.lcGrid
                    x: 6; y: 6
                    width: lcShownLabel.implicitWidth + 10; height: lcShownLabel.implicitHeight + 6
                    radius: Theme.radiusSmall
                    color: Theme.scrimLight
                    UiText {
                        id: lcShownLabel
                        anchors.centerIn: parent
                        color: Theme.textOnPicture
                        text: card.lcBefore ? "Before · the technical base"
                                            : (card.lcShown + 1) + " · " + (card.lcOpts[card.lcShown] ? card.lcOpts[card.lcShown].name : "")
                                              + (card.lcOpts[card.lcShown] && card.lcOpts[card.lcShown].id === card.lcRecommended ? " · recommended" : "")
                    }
                }
                Rectangle {
                    anchors.right: parent.right; anchors.bottom: parent.bottom; anchors.margins: 6
                    width: lcWhy.implicitWidth + 10; height: lcWhy.implicitHeight + 6
                    radius: Theme.radiusSmall
                    color: Theme.scrimLight
                    UiText {
                        id: lcWhy
                        anchors.centerIn: parent
                        role: "meta"
                        color: Theme.textOnPicture
                        text: (card.lcShot + 1) + " of " + card.lcFrames.length + " · " + (card.lcFrame.why || "")
                              + (card.lcZoom ? " · 100 %" : "") + (lcMain.fullReady || card.lcGrid ? "" : " · full quality coming")
                    }
                }
            }

            // -------------------------------------------------------- [scrub] the take of this moment, to scrub
            ScrubStrip {
                id: lcScrubStrip
                objectName: "lookScrubStrip"
                Layout.fillWidth: true
                Layout.preferredHeight: 28
                visible: (card.lcFrame.path || "").length > 0
                source: card.lcFrame.path || ""
                duration: lcScrubEngine.duration
                fps: lcScrubEngine.fps > 0 ? lcScrubEngine.fps : 24
                seconds: card.lcScrubT >= 0 ? card.lcScrubT : (card.lcFrame.time_s || 0)
                // the picked moments of this take
                marks: card.lcFrames.filter(function (f) { return f.clip === card.lcFrame.clip }).map(function (f) { return { t: f.time_s } })
                onSeek: function (t) { lcKeys.forceActiveFocus(); card.lcScrubTo(t) }
            }

            // -------------------------------------------------------- the moments
            Row {
                id: lcStrip
                objectName: "lookCompareMoments"
                Layout.fillWidth: true
                Layout.preferredHeight: 34
                spacing: 4
                Repeater {
                    model: card.lcFrames.length
                    delegate: Item {
                        required property int index
                        width: 56; height: 32
                        readonly property var fr: card.lcFrames[index] || ({})
                        GradedFrame {
                            anchors.fill: parent
                            source: card.lcUrl(parent.fr.small)
                            lut: card.lcLut(card.lcShown, parent.fr.clip || "")
                            pixelAspect: parent.fr.pixelAspect || 1
                            fillMode: Image.PreserveAspectCrop
                        }
                        Rectangle {
                            anchors.fill: parent
                            color: "transparent"
                            border.width: index === card.lcShot ? Theme.selectWidth : 1
                            border.color: index === card.lcShot ? Theme.select : Theme.pictureEdge
                        }
                        MouseArea {
                            anchors.fill: parent
                            onClicked: { lcKeys.forceActiveFocus(); card.lcShot = index; card.saveUi({ shot: index }) }
                        }
                        Accessible.role: Accessible.Button
                        Accessible.name: "Moment " + (index + 1) + ": " + (fr.why || "")
                    }
                }
            }

            // -------------------------------------------------------- the looks, each with its two lines
            Column {
                id: lcRows
                objectName: "lookCompareRows"
                Layout.fillWidth: true
                spacing: 1
                Repeater {
                    model: card.lcOpts.length
                    delegate: Rectangle {
                        id: row
                        required property int index
                        readonly property var o: card.lcOpts[index] || ({})
                        readonly property bool isShown: index === card.lcShown
                        readonly property bool isApplied: o.id === card.lcAppliedId
                        objectName: "lookRow" + index
                        width: lcRows.width
                        height: 34
                        color: isShown ? Theme.controlSelected : rowMouse.containsMouse ? Theme.panelAlt : "transparent"
                        radius: Theme.radiusSmall
                        Accessible.role: Accessible.Button
                        Accessible.name: (index + 1) + ", " + (o.name || "") + (o.id === card.lcRecommended ? ", recommended" : "")
                                         + (isApplied ? ", in use" : "") + ". " + (o.feel || "") + " " + (o.technical || "")
                        MouseArea {
                            id: rowMouse
                            anchors.fill: parent
                            hoverEnabled: true
                            onClicked: { lcKeys.forceActiveFocus(); card.lcShow(row.index) }
                            onDoubleClicked: card.lcUse(row.index)
                        }
                        UiText {
                            id: rowKey
                            x: 6; y: 3
                            width: 12
                            role: "value"
                            text: String(row.index + 1)
                        }
                        UiText {
                            id: rowName
                            x: 22; y: 3
                            width: Math.min(150, parent.width * 0.28)
                            role: "value"
                            font.weight: Theme.fontWeightMedium
                            text: row.o.name || ""
                        }
                        UiText {
                            x: 22; y: 18
                            width: rowName.width
                            role: "meta"
                            color: row.isApplied ? Theme.ok : row.o.id === card.lcRecommended ? Theme.warn : Theme.text3
                            text: row.isApplied ? "In use" : card.lcApplying === row.o.id ? "Using…" : row.o.id === card.lcRecommended ? "★ Recommended" : ""
                        }
                        UiText {
                            x: rowName.x + rowName.width + 8; y: 3
                            width: parent.width - x - 6
                            color: Theme.textPrimary
                            text: row.o.feel || (card.lcLinesPending ? "Listening to how it feels…" : "")
                        }
                        UiText {
                            x: rowName.x + rowName.width + 8; y: 18
                            width: parent.width - x - 6
                            role: "meta"
                            text: row.o.technical || (card.lcLinesPending ? "Measuring the difference…" : "")
                        }
                    }
                }
            }

            // -------------------------------------------------------- choose, modes, and the one status line
            RowLayout {
                Layout.fillWidth: true
                Layout.preferredHeight: Theme.controlHeight
                spacing: Theme.space4
                Button {
                    objectName: "lookUse"
                    primary: true
                    text: card.lcOpts[card.lcShown] ? (card.lcOpts[card.lcShown].id === card.lcAppliedId ? "In use" : "Use " + card.lcOpts[card.lcShown].name) : "Use"
                    enabled: card.interactive && card.lcOpts.length > 0 && !card.lcApplying.length
                             && (card.lcOpts[card.lcShown] || {}).id !== card.lcAppliedId
                    busy: card.lcApplying.length > 0
                    tooltip: "Use the look you see on the cut (Return)"
                    Layout.maximumWidth: 200
                    onClicked: card.lcUse(card.lcShown)
                }
                Button {
                    objectName: "lookBefore"
                    text: "Before"
                    tooltip: "Hold to see the technical base (hold B)"
                    onPressedChanged: card.lcBefore = pressed
                }
                Button {
                    objectName: "lookGrid"
                    text: "Side by side"
                    checkable: true
                    checked: card.lcGrid
                    tooltip: "All looks side by side (G)"
                    onClicked: { lcKeys.forceActiveFocus(); card.lcToggleGrid() }
                }
                Button {
                    objectName: "lookZoom"
                    text: "100 %"
                    checkable: true
                    checked: card.lcZoom
                    tooltip: "Every pixel of the full-quality frame; drag to look around (Z)"
                    onClicked: { lcKeys.forceActiveFocus(); card.lcToggleZoom() }
                }
                Item { Layout.fillWidth: true }
            }
            UiText {
                objectName: "lookStatus"
                Layout.fillWidth: true
                Layout.preferredHeight: 14
                role: "meta"
                color: card.lcMessageTone === "error" ? Theme.danger : card.lcMessageTone === "ok" ? Theme.ok : Theme.text3
                text: card.lcMessage.length ? card.lcMessage
                      : card.lcRecommended.length && payload.recommendedWhy ? "Recommended: " + card.lcNameOf(card.lcRecommended) + ". " + payload.recommendedWhy + "."
                      : "1–9 a look · ← → a moment · hold B before · G side by side · Z 100 %"
            }
        }
    }
}
