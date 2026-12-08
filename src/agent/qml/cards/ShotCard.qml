/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import QtQuick.Layouts
import ".."
import "../controls"
import "../views/grade"

// Watching one shot inside the conversation (README 27, MISSING-UI "watching one shot"): the shot's take in the scrub
// player through its current look. Drag the strip, Left / Right a frame (Shift: a second), Space plays, Home / End.
// payload (shot.show): shot (its caption), source (the take), at (seconds), pixelAspect, grade? (its look), look
//   ("with its look" | "as shot"), steady? {track, cropUsed, maxCrop, zoom} (the crop the artist chose: the picture is
//   shown steadied, as the export makes it; "As shot" / "Steadied" switches)
CardFrame {
    id: card
    title: payload.title || "Watching"
    subtitle: payload.subtitle || ""
    summary: (payload.shot || "") + (payload.look ? " · " + payload.look : "") + (payload.steady ? " · steadied" : "")
    property bool shSteadied: ui && ui.steadied !== undefined ? ui.steadied : true
    requiredFields: ({ "source": "string" })

    LutSource { id: shLutSrc; gradeId: card.cardId + ":shot"; grade: card.payload.grade || null }
    readonly property Item shLut: payload.grade ? shLutSrc.lutItem : null
    readonly property alias shPlayer: player   // checks

    ColumnLayout {
        width: parent.width
        spacing: Theme.space3

        ScrubPlayer {
            id: player
            objectName: "shotPlayer"
            Layout.fillWidth: true
            // the picture as wide as the card allows, and the whole card (picture, strip, controls) inside the visible
            // conversation at any window size: the "Latest" band over the list's foot and a breath of margin kept clear
            readonly property real picW: Math.min(width, 640 * 16 / 9)
            readonly property real room: card.viewHeight > 0
                ? card.viewHeight - card.frameChrome - shCtl.implicitHeight - parent.spacing
                  - Theme.space4 - stripHeight - 6
                : 1e6
            readonly property real picH: Math.max(Theme.controlHeight * 2, Math.min(Math.round(picW * 9 / 16), Math.floor(room)))
            Layout.preferredHeight: picH + stripHeight + 6
            source: card.payload.source || ""
            lut: card.shLut
            pixelAspect: card.payload.pixelAspect || 1
            steadyFile: card.payload.steady ? card.payload.steady.track || "" : ""
            steadied: card.shSteadied
            focus: true
            Component.onCompleted: if (card.payload.at > 0) seconds = card.payload.at
        }

        RowLayout {
            id: shCtl
            objectName: "shotControls"
            Layout.fillWidth: true
            spacing: Theme.space3
            UiText {
                Layout.fillWidth: true
                role: "meta"
                color: Theme.text2
                elide: Text.ElideRight
                text: player.status === "making" ? "Getting this take ready to scrub; it plays from the original meanwhile."
                    : player.status === "error" ? "This take cannot be scrubbed quickly; the picture follows more slowly."
                    : (card.payload.look === "as shot" ? "As shot, without a look. " : "")
                      + (player.showsSteadied ? "Steadied as it will be exported (" + (Math.round(player.steadyCrop * 10) / 10) + " % crop). "
                         : card.payload.steady ? "As shot, without the steadying. " : "")
                      + "Drag along the strip; arrow keys step a frame, Space plays."
            }
            Button {
                objectName: "shotSteadied"
                small: true
                visible: !!card.payload.steady
                text: card.shSteadied ? "As shot" : "Steadied"
                tooltip: card.shSteadied ? "Show the picture without the steadying" : "Show the picture steadied, as it will be exported"
                onClicked: { card.shSteadied = !card.shSteadied; card.saveUi({ steadied: card.shSteadied }); player.forceActiveFocus() }
            }
            Button {
                objectName: "shotPlay"
                small: true
                text: player.playing ? "Pause" : "Play"
                onClicked: { player.forceActiveFocus(); player.engine.playing = !player.engine.playing }
            }
        }
    }
}
