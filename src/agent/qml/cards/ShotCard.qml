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
//   ("with its look" | "as shot")
CardFrame {
    id: card
    title: payload.title || "Watching"
    subtitle: payload.subtitle || ""
    summary: (payload.shot || "") + (payload.look ? " · " + payload.look : "")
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
            // the picture as wide as the card allows, never taller than a laptop's conversation leaves room for
            readonly property real picW: Math.min(width, 640 * 16 / 9)
            Layout.preferredHeight: Math.round(picW * 9 / 16) + stripHeight + 6
            source: card.payload.source || ""
            lut: card.shLut
            pixelAspect: card.payload.pixelAspect || 1
            focus: true
            Component.onCompleted: if (card.payload.at > 0) seconds = card.payload.at
        }

        RowLayout {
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
                      + "Drag along the strip; arrow keys step a frame, Space plays."
            }
            Button {
                small: true
                text: player.playing ? "Pause" : "Play"
                onClicked: { player.forceActiveFocus(); player.engine.playing = !player.engine.playing }
            }
        }
    }
}
