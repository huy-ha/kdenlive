/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import QtQuick.Layouts
import ".."
import "../controls"

// quality-choice (README 34, deliver.quality_choice): the same few seconds of the longest takes at several picture
// quality levels, side by side at full detail (one sheet: a row per take, a column per level), and under it each level
// with the measured size of the whole set. The artist picks a level (deliver.quality_pick: the export card for those
// takes at that level); nothing is exported here.
// payload:
//   phase (measuring | ready | failed), line, sheet (picture), levels [{quality, words, set_words}], picked
CardFrame {
    id: card
    readonly property var qcP: payload || ({})
    readonly property var qcLevels: qcP.levels || []
    property string qcStatus: ""

    title: "How fine should it be?"
    icon: "film"
    pinnable: true
    summary: qcP.picked ? "Picked: " + card.qcWords(qcP.picked) : qcP.phase === "ready" ? "Quality levels side by side" : "Making the comparison"

    function qcWords(q) {
        for (var i = 0; i < qcLevels.length; ++i)
            if (qcLevels[i].quality === q) return qcLevels[i].words
        return ""
    }
    function qcPick(q) {
        if (!interactive || pending) return
        qcStatus = ""
        call("deliver.quality_pick", { cardId: cardId, quality: q }).then(function (r) { card.qcStatus = r.line || ""; emitEvent("picked", { quality: q }) },
                                                                        function (e) { card.qcStatus = card.artistError(e, "That level could not be picked") })
    }

    ColumnLayout {
        width: parent.width
        spacing: Theme.space3

        UiText {
            objectName: "qualityLine"
            Layout.fillWidth: true
            wrapMode: Text.Wrap
            maximumLineCount: 3
            elide: Text.ElideRight
            text: card.qcP.line || ""
        }

        FrameImage {   // the sheet: shown whole; open it to see it at full size
            objectName: "qualitySheet"
            Layout.fillWidth: true
            Layout.preferredHeight: width * 0.55
            fill: false
            source: !card.qcP.sheet ? "" : card.qcP.sheet.charAt(0) === "/" ? "file://" + card.qcP.sheet : card.qcP.sheet
            label: ""
            placeholder: card.qcP.phase === "measuring" ? "Making the same seconds at each level…" : ""
            onClicked: if (card.qcP.sheet && card.qcP.sheet.charAt(0) === "/") Qt.openUrlExternally("file://" + card.qcP.sheet)   // full size: every cell at 100 %
        }

        Flow {
            objectName: "qualityLevels"
            Layout.fillWidth: true
            spacing: Theme.space2
            Repeater {
                model: card.qcLevels
                delegate: Button {
                    required property var modelData
                    objectName: "qualityPick_" + modelData.quality
                    small: true
                    primary: card.qcP.picked === modelData.quality
                    text: modelData.words + " · " + modelData.set_words
                    enabled: card.interactive && !card.pending && card.qcP.phase === "ready"
                    onClicked: card.qcPick(modelData.quality)
                }
            }
        }

        UiText {
            Layout.fillWidth: true
            color: Theme.text2
            elide: Text.ElideRight
            text: card.qcStatus || (card.qcP.picked ? "" : "Nothing is exported until you pick a level and press Export.")
        }
    }
}
