/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import QtQuick.Layouts
import ".."
import "../controls"

// sound: a better recording for a take (README "sound"). Posted by sound.samples. The same passage in each version,
// played in place (a row, or the keys 1-5; a flip keeps the place in the passage), the handover moment with its reason
// in words and a nudge (earlier / later by a second), the room amount, and the choice: "Use this" / "Keep the camera's
// sound". The numbers beside it: offset, drift, how sure, background lowered by. Every row keeps its height.
// payload:
//   take (the tools' key, never shown), takeWords (the shot's caption), subtitle, versions [{key, words, file, seconds, from_s?}], passage (s), handoverAt, handoverBack, handoverLine,
//   room (0..100), numbers {offset, drift, sure, background, loudness}, choice ("" | camera | mix | clean), line
// (members are named sd… : CardFrame's own names must not be shadowed, README 2.9)
CardFrame {
    id: card
    readonly property var sdP: payload || ({})
    readonly property var sdVersions: sdP.versions || []
    readonly property var sdNumbers: sdP.numbers || ({})
    readonly property string sdChoice: sdP.choice || ""
    property int sdPlaying: -1
    property string sdStatus: ""
    property real sdRoom: sdP.room !== undefined ? sdP.room : 30
    property bool sdRemaking: false

    title: "Sound"
    icon: "audio"
    subtitle: sdP.subtitle || sdP.takeWords || ""
    pinnable: true
    requiredFields: ({ "take": "string" })
    summary: sdChoice === "mix" ? "Uses the mix" : sdChoice === "clean" ? "Uses the cleaned voice"
           : sdChoice === "camera" ? "Keeps the camera's sound" : "A better recording for " + (sdP.takeWords || "the take")
    busyOverlay: sdRemaking
    busyText: "Making the mix again…"

    function sdSecs(s) { return s === undefined || s === null ? "" : (s < 120 ? Math.round(s * 10) / 10 + " s"
                                                                     : Math.floor(s / 60) + " min " + Math.round(s % 60) + " s") }
    function sdPlay(i) {
        if (i < 0 || i >= sdVersions.length) return
        sdStatus = ""
        var flip = sdPlaying >= 0 && sdPlaying !== i && sdVersions[i].key !== "handover" && sdVersions[sdPlaying].key !== "handover"
        var a = { file: sdVersions[i].file, at: 0, keepPosition: flip }
        sdPlaying = i
        call("sound.listen", a).then(function () { emitEvent("listen", { version: card.sdVersions[i].key }) },
                                     function (e) { card.sdPlaying = -1; card.sdStatus = card.artistError(e, "It did not play") })
    }
    function sdStop() {
        sdPlaying = -1
        call("sound.listen", { stop: true }).then(function () {}, function () {})
    }
    function sdRemake(tool, args, what) {
        if (!interactive || pending) return
        sdStatus = ""
        sdRemaking = true
        args.take = sdP.take
        args.cardId = cardId
        if (sdP.library) args.library = sdP.library
        call(tool, args).then(function () { card.sdRemaking = false; emitEvent(what, args) },
                              function (e) { card.sdRemaking = false; card.sdStatus = card.artistError(e, "That could not be changed") })
    }
    function sdUse(choice) {
        if (!interactive || pending) return
        sdStatus = ""
        var a = { take: sdP.take, choice: choice, cardId: cardId, words: choice === "camera" ? "Keep the camera's sound" : "Use this" }
        if (sdP.library) a.library = sdP.library
        call("sound.use", a)
            .then(function () { emitEvent("chosen", { choice: choice }) },
                  function (e) { card.sdStatus = card.artistError(e, "It was not chosen") })
    }

    Item {
        id: sdKeys
        objectName: "soundKeys"
        width: parent.width
        implicitHeight: sdColumn.implicitHeight
        activeFocusOnTab: true
        readonly property bool takesKeys: true
        Accessible.role: Accessible.Grouping
        Accessible.name: "Listen to the versions. Keys: 1 to 5 play a version from the same place, Space stops"
        Keys.onPressed: (e) => {
            if (e.key >= Qt.Key_1 && e.key <= Qt.Key_5 && !(e.modifiers & ~Qt.KeypadModifier)) card.sdPlay(e.key - Qt.Key_1)
            else if (e.key === Qt.Key_Space && card.sdPlaying >= 0) card.sdStop()
            else { e.accepted = false; return }
            e.accepted = true
        }
        FocusRing { target: sdKeys; shown: sdKeys.activeFocus && Theme.keyboardFocus }

        ColumnLayout {
            id: sdColumn
            width: parent.width
            spacing: Theme.space3

            UiText {
                Layout.fillWidth: true
                role: "meta"
                elide: Text.ElideRight
                text: card.sdVersions.length ? "The same " + card.sdSecs(card.sdVersions[0].seconds) + " from " + card.sdSecs(card.sdP.passage)
                                               + " of the take, each as loud as the camera. Press 1 to 5 to flip." : ""
            }

            Repeater {
                model: card.sdVersions
                delegate: Rectangle {
                    required property var modelData
                    required property int index
                    objectName: "soundVersion" + index
                    Layout.fillWidth: true
                    Layout.preferredHeight: Theme.controlHeight
                    radius: Theme.radius
                    color: card.sdPlaying === index ? Theme.controlSelected : (rowMouse.containsMouse ? Theme.controlHover : "transparent")
                    RowLayout {
                        anchors.fill: parent
                        anchors.leftMargin: Theme.space3
                        anchors.rightMargin: Theme.space3
                        spacing: Theme.space3
                        UiText { text: String(index + 1); role: "meta"; Layout.preferredWidth: 14 }
                        Icon { name: card.sdPlaying === index ? "pause" : "play"; size: Theme.iconSize - 3 }
                        UiText {
                            Layout.fillWidth: true
                            elide: Text.ElideRight
                            text: modelData.words + (modelData.key === "handover" ? " (from " + card.sdSecs(modelData.from_s) + ")" : "")
                        }
                        UiText {
                            role: "meta"
                            visible: (modelData.key === "room" && card.sdChoice === "mix") || (modelData.key === "clean" && card.sdChoice === "clean")
                                     || (modelData.key === "camera" && card.sdChoice === "camera")
                            text: "In use"
                        }
                    }
                    MouseArea {
                        id: rowMouse
                        anchors.fill: parent
                        hoverEnabled: true
                        onClicked: { sdKeys.forceActiveFocus(); card.sdPlaying === index ? card.sdStop() : card.sdPlay(index) }
                    }
                }
            }

            Separator { Layout.fillWidth: true }

            RowLayout {   // the handover: when, and a nudge
                Layout.fillWidth: true
                Layout.preferredHeight: Theme.controlHeight
                spacing: Theme.space3
                UiText { text: "Takes over"; role: "meta"; Layout.preferredWidth: 76 }
                UiText {
                    objectName: "soundHandoverAt"
                    role: "value"
                    text: card.sdP.handoverAt === undefined || card.sdP.handoverAt === null ? "never" : "at " + card.sdSecs(card.sdP.handoverAt)
                }
                Item { Layout.fillWidth: true }
                Button {
                    objectName: "soundEarlier"
                    small: true
                    text: "A second earlier"
                    enabled: card.interactive && !card.pending && card.sdP.handoverAt > 0
                    onClicked: card.sdRemake("sound.handover", { move: -1 }, "handover")
                }
                Button {
                    objectName: "soundLater"
                    small: true
                    text: "A second later"
                    enabled: card.interactive && !card.pending && card.sdP.handoverAt !== undefined && card.sdP.handoverAt !== null
                    onClicked: card.sdRemake("sound.handover", { move: 1 }, "handover")
                }
            }
            UiText {   // why, in words (two reserved lines)
                objectName: "soundHandoverWhy"
                Layout.fillWidth: true
                Layout.preferredHeight: Math.ceil(font.pixelSize * 1.35) * 2
                wrapMode: Text.Wrap
                maximumLineCount: 2
                elide: Text.ElideRight
                verticalAlignment: Text.AlignTop
                text: card.sdP.handoverLine || ""
            }

            Slider {
                objectName: "soundRoom"
                Layout.fillWidth: true
                label: "Room"
                from: 0; to: 100; step: 5; decimals: 0; unit: "%"
                bipolar: false
                value: card.sdRoom
                defaultValue: 30
                enabled: card.interactive && !card.pending
                onCommitted: function (v) { card.sdRoom = v; card.sdRemake("sound.mix", { room: Math.round(v) }, "room") }
            }

            UiText {   // the numbers
                objectName: "soundNumbers"
                Layout.fillWidth: true
                role: "meta"
                wrapMode: Text.Wrap
                maximumLineCount: 2
                text: [card.sdNumbers.offset, card.sdNumbers.drift, card.sdNumbers.sure, card.sdNumbers.background, card.sdNumbers.loudness]
                      .filter(function (s) { return !!s }).join(" · ")
            }

            RowLayout {
                Layout.fillWidth: true
                Layout.preferredHeight: Theme.controlHeightSmall
                spacing: Theme.space3
                UiText {   // one reserved line: a problem never moves the buttons
                    Layout.fillWidth: true
                    elide: Text.ElideRight
                    color: card.sdStatus ? Theme.danger : Theme.text2
                    text: card.sdStatus || (card.sdChoice === "mix" ? "This take uses the mix; exports carry it."
                                          : card.sdChoice === "clean" ? "This take uses the cleaned voice; exports carry it."
                                          : card.sdChoice === "camera" ? "This take keeps the camera's sound." : "")
                }
                Button {
                    objectName: "soundKeepCamera"
                    small: true
                    text: "Keep the camera's sound"
                    enabled: card.interactive && !card.pending && card.sdChoice !== "camera"
                    onClicked: card.sdUse("camera")
                }
                Button {
                    objectName: "soundUse"
                    small: true
                    primary: true
                    text: "Use this"
                    enabled: card.interactive && !card.pending && card.sdChoice !== "mix"
                    onClicked: card.sdUse("mix")
                }
            }
        }
    }
}
