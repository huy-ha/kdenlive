/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import QtQuick.Layouts
import ".."
import "../controls"

// match-photo: a look fitted to a reference picture the artist named (README "deliver", looks.match_photo). Three
// pictures of the same height on the same moment: the current grade, the new look, the reference; the numbers beside
// them (middle tones, darks, brights, warmth, colour) and, plainly, what cannot match and why. Offered only: "Use this
// look" (the artist's click) keeps it with the film and gives it to the shots; "Keep the current look" leaves all as is.
// payload:
//   phase (fitting | ready | failed), line, pictures {current, new, reference}, numbers {current, new, reference: {middle,
//   darks, brights, warmth, colour}}, cannot [sentence], applied, kept, use (the tool of "Use this look": default
//   looks.use_matched; looks.like_photograph's card: looks.use_like_photograph)
CardFrame {
    id: card
    readonly property var mpP: payload || ({})
    readonly property var mpPics: mpP.pictures || ({})
    readonly property var mpNum: mpP.numbers || ({})
    property string mpStatus: ""

    title: "Like the picture"
    icon: "color"
    pinnable: true
    summary: mpP.applied ? "Shots now have the look like the picture" : mpP.phase === "ready" ? "A look like the picture, offered" : "Fitting a look to the picture"

    function mpUse() {
        if (!interactive || pending || mpP.applied) return
        mpStatus = ""
        // [fold] the photograph card names its own tool (each take its own grade); default the fitted look for all
        call(mpP.use || "looks.use_matched", { cardId: cardId }).then(function (r) { card.mpStatus = r.line || ""; emitEvent("used", {}) },
                                                          function (e) { card.mpStatus = card.artistError(e, "The look was not given to the shots") })
    }
    function mpRow(n) {
        if (!n) return ""
        return "middle " + Math.round(n.middle * 100) + " · darks " + Math.round(n.darks * 100) + " · brights " + Math.round(n.brights * 100)
               + " · warmth " + (n.warmth >= 0 ? "+" : "") + Math.round(n.warmth * 1000) + " · colour " + Math.round(n.colour * 1000)
    }

    ColumnLayout {
        width: parent.width
        spacing: Theme.space3

        UiText {
            objectName: "matchLine"
            Layout.fillWidth: true
            Layout.preferredHeight: Math.ceil(font.pixelSize * 1.35) * 3
            wrapMode: Text.Wrap
            maximumLineCount: 3
            elide: Text.ElideRight
            verticalAlignment: Text.AlignTop
            text: card.mpP.line || ""
        }

        RowLayout {   // current | new | reference, the same height
            id: mpRowPics
            objectName: "matchPictures"
            Layout.fillWidth: true
            spacing: Theme.space2
            readonly property real h: Math.max(60, Math.min(220, (card.width - 2 * Theme.margin - 2 * spacing) / (16 / 9 + 16 / 9 + 1.5)))
            Repeater {
                model: [{ key: "current", words: "Now" }, { key: "new", words: "New look" }, { key: "reference", words: "The picture" }]
                delegate: FrameImage {
                    required property var modelData
                    objectName: "matchPicture_" + modelData.key
                    Layout.preferredHeight: mpRowPics.h
                    Layout.preferredWidth: mpRowPics.h * aspect
                    aspect: modelData.key === "reference" ? 1.5 : 16 / 9
                    fill: false
                    source: card.mpPics[modelData.key] ? "file://" + card.mpPics[modelData.key] : ""
                    label: modelData.words
                    placeholder: card.mpP.phase === "fitting" ? "Fitting…" : ""
                }
            }
            Item { Layout.fillWidth: true }
        }

        UiText {
            objectName: "matchNumbers"
            Layout.fillWidth: true
            role: "meta"
            wrapMode: Text.Wrap
            maximumLineCount: 3
            text: card.mpNum.current ? "Now: " + card.mpRow(card.mpNum.current) + "\nNew look: " + card.mpRow(card.mpNum.new)
                                       + "\nThe picture: " + card.mpRow(card.mpNum.reference) : ""
        }

        UiText {   // what cannot match, plainly
            objectName: "matchCannot"
            Layout.fillWidth: true
            wrapMode: Text.Wrap
            maximumLineCount: 3
            visible: (card.mpP.cannot || []).length > 0
            text: (card.mpP.cannot || []).join(" ")
        }

        RowLayout {
            Layout.fillWidth: true
            Layout.preferredHeight: Theme.controlHeightSmall
            spacing: Theme.space3
            UiText {
                Layout.fillWidth: true
                elide: Text.ElideRight
                color: Theme.text2
                text: card.mpStatus || (card.mpP.applied ? "Given to the shots; undo takes it back." : "Nothing changes until you choose.")
            }
            Button {
                objectName: "matchKeep"
                small: true
                text: "Keep the current look"
                enabled: card.interactive && !card.pending && !card.mpP.applied
                onClicked: { card.mpStatus = "The shots keep their look."; card.emitEvent("kept", {}) }
            }
            Button {
                objectName: "matchUse"
                small: true
                primary: true
                text: "Use this look"
                busy: card.pending
                enabled: card.interactive && !card.pending && card.mpP.phase === "ready" && !card.mpP.applied
                onClicked: card.mpUse()
            }
        }
    }
}
