/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import QtQuick.Layouts
import org.kde.kdenlive.scrub 1.0
import ".."
import "../controls"
import "../views/grade"

// The crop card (README "Steadying", ASKS M6 / M7): how much of the frame the steadying may crop, shown on the take's
// own picture through the scrub player.
//   - the kept frame as an outline, the lost margin dimmed; live while the outline is dragged, the slider moved or a
//     number typed (SteadyPlan solves a new crop in milliseconds; the outline follows the steadied path frame by frame)
//   - "What the audience sees": the kept frame filled to the picture; "Only what is lost": the kept frame blacked out
//   - the strip marks where this crop cuts into something (detail or skin-coloured pixels in the margin: marksBasis)
//     and shades where the steadying had to give way; "Next place it cuts something" jumps between them
//   - the worst moment and a typical one as frames to judge on; percentage and pixels lost at the delivery size
//   - the crop fixed throughout, or easing out where it is calm (the same maximum; [steadyrender]): the outline's size
//     follows it frame by frame
//   - "Use this crop" / "Don't steady this" (steady.use: the artist's act); the export then makes the shot steadied.
// payload (steady.plan): source, surveyDir, maxCrop, allowedFrom, off, width, height, deliveryWidth, deliveryHeight,
//   verdict, surveyText, plan {cropUsed, gaveWay, marks, worst, typical, shakeBefore, shakeAfter}, used? {maxCrop | off}
// Keys: Left / Right a frame (Shift: a second), Space play, Up / Down the crop by 0.5 %, N the next place it cuts
// something, W the worst moment, T a typical one, 1 / 2 / 3 the view.
CardFrame {
    id: card
    title: payload.title || "Steadying: how much may be cropped"
    subtitle: payload.subtitle || ""
    summary: payload.used ? (payload.used.off ? "Not steadied" : "Crop up to " + scFmt(payload.used.maxCrop) + " %") : ""
    requiredFields: ({ "source": "string", "surveyDir": "string" })

    readonly property string scSource: payload.source || ""
    property real scCrop: ui && ui.crop !== undefined ? ui.crop : (payload.maxCrop !== undefined ? payload.maxCrop : 3)
    property int scView: ui && ui.view !== undefined ? ui.view : 0          // 0 kept frame, 1 audience, 2 only what is lost
    property string scZoom: ui && ui.zoom !== undefined ? ui.zoom : (payload.zoom || "fixed")   // "fixed" | "eased"
    readonly property int scDeliveryW: payload.deliveryWidth || payload.width || 3840
    readonly property int scDeliveryH: payload.deliveryHeight || payload.height || 2160
    property string scMessage: ""
    property string scUsing: ""
    // for checks: the outline's rectangle in picture parts, and how long the last solve took
    // (plan.solveMs changes on every solve: the binding re-reads the rectangle when the crop changes, not only the frame)
    readonly property var scRect: plan.loaded && plan.solveMs >= 0 ? plan.rectAt(player.frame) : ({ cx: 0.5, cy: 0.5, angle: 0, k: 1 })
    readonly property real scSolveMs: plan.solveMs
    readonly property Item scPlayer: player        // checks: the scrub player (benchDrag, engine)
    readonly property QtObject scPlan: plan        // checks: the live solver

    function scFmt(v) { return (Math.round(v * 10) / 10).toString() }
    function scSetCrop(v) {
        v = Math.max(0, Math.min(15, Math.round(v * 10) / 10))
        if (v === scCrop) return
        scCrop = v
        saveUi({ crop: v })
    }
    function scSeek(t) { if (t >= 0) { player.seconds = t; player.forceActiveFocus() } }
    function scNext(dir) { scSeek(plan.nextMark(player.seconds, dir === undefined ? 1 : dir)) }
    function scSetView(i) { scView = i; saveUi({ view: i }) }
    function scUse(off) {
        if (!interactive) return
        scUsing = off ? "off" : "crop"
        scMessage = ""
        var args = off ? { take: scSource, off: true, words: "Don't steady this" }
                       : { take: scSource, maxCrop: scCrop, zoom: scZoom,
                           words: "Use this crop (" + scFmt(scCrop) + " %" + (scZoom === "eased" ? ", easing out where it is calm" : "") + ")" }
        call("steady.use", args).then(function (r) {
            scUsing = ""
            scMessage = r && r.text ? r.text : ""
            chat.updateCard(cardId, { used: off ? { off: true } : { maxCrop: scCrop, zoom: scZoom } })
            emitEvent(off ? "steady-off" : "steady-crop", { crop: scCrop })
        }, function (e) { scUsing = ""; scMessage = artistError(e, "Could not keep this choice") })
    }

    // the take's grade, when the payload carries one: scrubbing shows the look (GradeService LUT, lut3d.frag)
    LutSource { id: scLutSrc; gradeId: card.cardId + ":steady"; grade: payload.grade || null }
    readonly property Item scLut: payload.grade ? scLutSrc.lutItem : null

    // the slider and the number follow the crop whoever set it (their own edits replace their value bindings)
    onScCropChanged: { if (cropSlider.value !== scCrop) cropSlider.value = scCrop; if (cropField.value !== scCrop) cropField.value = scCrop }

    SteadyPlan {
        id: plan
        surveyDir: payload.surveyDir || ""
        maxCrop: card.scCrop
        zoom: card.scZoom
    }

    ColumnLayout {
        width: parent.width
        spacing: Theme.space3

        UiText {
            Layout.fillWidth: true
            text: payload.surveyText || ""
            wrapMode: Text.WordWrap
            color: Theme.text2
            visible: text.length > 0
        }

        ScrubPlayer {
            id: player
            objectName: "steadyPlayer"
            Layout.fillWidth: true
            Layout.preferredHeight: width * 9 / 16 + stripHeight + 6
            source: card.scSource
            lut: card.scLut
            focus: true
            marks: plan.marks.map(function (m) { return { t: m.t, color: m.why.indexOf("skin") >= 0 ? Theme.warn : Theme.select } })
            ranges: plan.gaveWay.map(function (g) { return { from: g[0], to: g[1], color: Qt.rgba(Theme.danger.r, Theme.danger.g, Theme.danger.b, 0.33) } })
            Keys.priority: Keys.BeforeItem
            Keys.onPressed: function (e) {
                if (e.key === Qt.Key_Up) { card.scSetCrop(card.scCrop + 0.5); e.accepted = true }
                else if (e.key === Qt.Key_Down) { card.scSetCrop(card.scCrop - 0.5); e.accepted = true }
                else if (e.key === Qt.Key_N) { card.scNext(1); e.accepted = true }
                else if (e.key === Qt.Key_W && plan.worst.t !== undefined) { card.scSeek(plan.worst.t); e.accepted = true }
                else if (e.key === Qt.Key_T && plan.typical.t !== undefined) { card.scSeek(plan.typical.t); e.accepted = true }
                else if (e.key >= Qt.Key_1 && e.key <= Qt.Key_3) { card.scSetView(e.key - Qt.Key_1); e.accepted = true }
            }

            // ---- overlays, in picture coordinates (geometry only: they cost nothing while scrubbing)
            Item {
                id: keep
                objectName: "steadyKeep"
                anchors.fill: parent
                clip: true
                readonly property var r: card.scRect
                // [steadyrender] the rolling-shutter shear (the export's mapping: x += rs (y - centre) in width units per
                // height), applied around the picture's middle row over the rotated rectangle: the outline is the export's
                Item {
                    id: shearBox
                    width: keep.width; height: keep.height
                    readonly property real shear: (keep.r.rs || 0) * keep.width / Math.max(1, keep.height)
                    transform: Matrix4x4 {
                        matrix: Qt.matrix4x4(1, shearBox.shear, 0, -shearBox.shear * keep.height / 2,
                                             0, 1, 0, 0,
                                             0, 0, 1, 0,
                                             0, 0, 0, 1)
                    }
                // the kept frame's rectangle, rotated about its centre
                Item {
                    id: keptBox
                    objectName: "steadyOutline"
                    width: keep.width * keep.r.k
                    height: keep.height * keep.r.k
                    x: keep.width * keep.r.cx - width / 2
                    y: keep.height * keep.r.cy - height / 2
                    rotation: keep.r.angle * 180 / Math.PI
                    // the lost margin, dimmed (or shown alone): four bands around the kept frame, larger than the picture
                    readonly property color dim: card.scView === 2 ? "transparent" : Theme.scrimCrop
                    Rectangle { x: -keep.width * 2; y: -keep.height * 2; width: keep.width * 4 + keptBox.width; height: keep.height * 2; color: keptBox.dim; visible: card.scView !== 1 }
                    Rectangle { x: -keep.width * 2; y: keptBox.height; width: keep.width * 4 + keptBox.width; height: keep.height * 2; color: keptBox.dim; visible: card.scView !== 1 }
                    Rectangle { x: -keep.width * 2; y: 0; width: keep.width * 2; height: keptBox.height; color: keptBox.dim; visible: card.scView !== 1 }
                    Rectangle { x: keptBox.width; y: 0; width: keep.width * 2; height: keptBox.height; color: keptBox.dim; visible: card.scView !== 1 }
                    // "only what is lost": the kept frame blacked out, the margin left as it is
                    Rectangle { anchors.fill: parent; color: Theme.matte; visible: card.scView === 2 }
                    Rectangle {
                        anchors.fill: parent
                        color: "transparent"
                        border.color: card.scView === 2 ? Theme.warn : Theme.textOnPicture
                        border.width: 1.5
                        visible: card.scView !== 1
                    }
                }
                }
                // drag the outline: the distance from the centre sets the crop
                MouseArea {
                    anchors.fill: parent
                    enabled: card.scView !== 1
                    preventStealing: true
                    cursorShape: Qt.SizeFDiagCursor
                    function apply(m) {
                        var dx = Math.abs(m.x - width * keep.r.cx) / (width / 2)
                        var dy = Math.abs(m.y - height * keep.r.cy) / (height / 2)
                        card.scSetCrop((1 - Math.min(1, Math.max(dx, dy))) * 100)
                    }
                    onPressed: function (m) { player.forceActiveFocus(); apply(m) }
                    onPositionChanged: function (m) { if (pressed) apply(m) }
                }
            }
        }

        // "what the audience sees": the kept frame filled to the picture, drawn from the same texture
        // (a second view of the scrub player's frame through a transform: no extra decode)
        Item {
            id: audience
            visible: card.scView === 1
            parent: player
            x: player.pictureRect.x; y: player.pictureRect.y
            width: player.pictureRect.width; height: player.pictureRect.height
            clip: true
            // the export's own mapping in the display shader (centre, roll, zoom and the rolling-shutter shear)
            GradedFrame {
                objectName: "steadyAudience"
                lut: card.scLut
                anchors.fill: parent
                frameSource: player.engine
                frameSize: Qt.size(player.engine.frameWidth, player.engine.frameHeight)
                stab: keep.r
            }
        }

        // ---- the crop
        RowLayout {
            Layout.fillWidth: true
            spacing: Theme.space3
            Slider {
                id: cropSlider
                objectName: "steadyCropSlider"
                Layout.fillWidth: true
                label: "Crop up to"
                from: 0; to: 10
                value: card.scCrop
                defaultValue: 3
                bipolar: false
                showField: false
                onEdited: function (v) { card.scSetCrop(v) }
            }
            NumberField {
                id: cropField
                objectName: "steadyCropField"
                Layout.preferredWidth: 70
                value: card.scCrop
                from: 0; to: 15; step: 0.1; decimals: 1; unit: "%"
                defaultValue: 3
                onEdited: function (v) { card.scSetCrop(v) }
            }
        }
        UiText {
            objectName: "steadyNumbers"
            Layout.fillWidth: true
            wrapMode: Text.WordWrap
            text: plan.loaded
                  ? ("Keeps " + Math.round(card.scDeliveryW * (1 - card.scCrop / 100)) + " of " + card.scDeliveryW + " pixels across ("
                     + Math.round(card.scDeliveryW * card.scCrop / 100) + " lost) and " + Math.round(card.scDeliveryH * (1 - card.scCrop / 100))
                     + " of " + card.scDeliveryH + " down (" + Math.round(card.scDeliveryH * card.scCrop / 100) + " lost). Uses "
                     + card.scFmt(plan.cropUsed) + " %"
                     + (plan.gaveWay.length ? ", gives way in " + plan.gaveWay.length + (plan.gaveWay.length === 1 ? " place" : " places") : "")
                     + ". Shake " + plan.shakeBefore.toFixed(2) + " → " + plan.shakeAfter.toFixed(2) + " % of the frame."
                     + (card.scZoom === "eased" && plan.keptMore > 0.05
                        ? " Easing out, it crops " + card.scFmt(plan.cropMin) + " % where it is calmest and keeps "
                          + card.scFmt(plan.keptMore) + " % more of the frame on average." : ""))
                  : "Measuring the take…"
            color: Theme.textPrimary
        }
        UiText {
            Layout.fillWidth: true
            visible: plan.marks.length > 0 || plan.gaveWay.length > 0
            wrapMode: Text.WordWrap
            color: Theme.text3
            text: "Marks: where this crop cuts into " + (plan.marksBasis.indexOf("skin") >= 0 ? "detail or skin-coloured pixels at the edge" : "detail at the edge")
                  + " (measured, no subject tracking); red: where the steadying gives way."
        }

        Segmented {
            objectName: "steadyZoom"
            model: ["The same crop throughout", "Ease out where it is calm"]
            currentIndex: card.scZoom === "eased" ? 1 : 0
            onActivated: function (i) { card.scZoom = i === 1 ? "eased" : "fixed"; card.saveUi({ zoom: card.scZoom }) }
        }

        Segmented {
            objectName: "steadyView"
            model: ["Kept frame", "What the audience sees", "Only what is lost"]
            currentIndex: card.scView
            onActivated: function (i) { card.scSetView(i) }
        }

        Flow {
            Layout.fillWidth: true
            spacing: Theme.space2
            Button { text: "Worst moment"; small: true; enabled: plan.worst.t !== undefined; onClicked: card.scSeek(plan.worst.t); tooltip: "W" }
            Button { text: "A typical moment"; small: true; enabled: plan.typical.t !== undefined; onClicked: card.scSeek(plan.typical.t); tooltip: "T" }
            Button { text: "Next place it cuts something"; small: true; enabled: plan.marks.length > 0 || plan.gaveWay.length > 0; onClicked: card.scNext(1); tooltip: "N" }
        }

        RowLayout {
            Layout.fillWidth: true
            spacing: Theme.space2
            Button {
                objectName: "steadyUse"
                text: "Use this crop"
                variant: "primary"
                busy: card.scUsing === "crop"
                enabled: card.interactive && card.scUsing.length === 0
                onClicked: card.scUse(false)
            }
            Button {
                text: "Don't steady this"
                enabled: card.interactive && card.scUsing.length === 0
                busy: card.scUsing === "off"
                onClicked: card.scUse(true)
            }
            Item { Layout.fillWidth: true }
        }
        UiText { Layout.fillWidth: true; visible: card.scMessage.length > 0; text: card.scMessage; wrapMode: Text.WordWrap; color: Theme.text2 }
    }
}
