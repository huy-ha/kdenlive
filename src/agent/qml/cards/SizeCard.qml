/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import QtQuick.Window
import QtQuick.Layouts
import ".."
import "../controls"

// size: what each way of making the film costs, measured on this shot with its look and its sound (README "deliver").
// Posted by deliver.sizes. Rows arrive as they are measured ("measuring" until then): frame size and picture step in
// words, its size, its time; the sound levels with their sizes; the state of the Mac in one line. Two rows (A and B)
// are compared at ACTUAL PIXELS on the same moment and the same region (one device pixel per picture pixel; A / B or
// Space flips); the sound levels are played from the same passage. Choosing is the artist's click: "Make this one".
// payload:
//   rows [{id, words, frame, step, size, time, seconds_low, seconds_high, error_pct, book}], sound {words, rates [{key,
//   words, size, kbps}]}, condition {words, battery, busy}, phase (measuring | ready | failed), line, compare {a, b,
//   line, region}, comparing, listen {files [{key, words, file}], line}, chosen {row, sound}
// (members are named sz… : CardFrame's own names must not be shadowed, README 2.9)
CardFrame {
    id: card
    readonly property var szP: payload || ({})
    readonly property var szRows: szP.rows || []
    readonly property var szRates: (szP.sound || {}).rates || []
    readonly property var szCmp: szP.compare || null
    readonly property var szListen: (szP.listen || {}).files || []
    readonly property bool szMeasuring: (szP.phase || "measuring") === "measuring"
    property string szA: ""
    property string szB: ""
    property int szSound: 0
    property bool szShowB: false
    property bool szScreen: false
    property int szPlaying: -1
    property string szStatus: ""

    title: "Sizes"
    icon: "film"
    subtitle: szP.subtitle || ""
    pinnable: true
    summary: szP.chosen ? "Chosen: " + szWordsOf(szP.chosen.row) : (szMeasuring ? "Measuring sizes" : szRows.length + " sizes measured")
    busyOverlay: !!szP.comparing
    busyText: "Making both at the same moment…"

    function szRowOf(id) { for (var i = 0; i < szRows.length; ++i) if (szRows[i].id === id) return szRows[i]; return null }
    function szWordsOf(id) { var r = szRowOf(id); return r ? r.words : "" }
    function szPick(id) {
        if (szA === id) { szA = szB; szB = ""; return }
        if (szB === id) { szB = ""; return }
        if (!szA.length) szA = id
        else { szB = szA; szA = id }
    }
    function szRange(r) {
        // "measuring" only while the measurement runs: a row that ended without a time says so
        if (r.seconds === undefined || r.seconds === null) return szMeasuring ? "time: measuring" : (r.time ? "time: " + r.time.replace(/^no time$/, "not known") : "time: not known")
        return r.time + (r.seconds_high > r.seconds * 1.5 ? " (up to " + Math.round(r.seconds_high) + " s)" : "")
    }
    function szCompare() {
        if (!szA.length || !szB.length || pending) return
        szStatus = ""
        call("deliver.compare", { cardId: cardId, a: szA, b: szB }).then(function () { card.szShowB = false; emitEvent("compared", { a: card.szA, b: card.szB }) },
                                                                        function (e) { card.szStatus = card.artistError(e, "They could not be compared") })
    }
    function szListenAll() {
        if (pending) return
        szStatus = ""
        call("deliver.listen", { cardId: cardId }).then(function () {}, function (e) { card.szStatus = card.artistError(e, "The sound could not be prepared") })
    }
    function szPlay(i) {
        if (i < 0 || i >= szListen.length) return
        var flip = szPlaying >= 0 && szPlaying !== i
        szPlaying = i
        call("sound.listen", { file: szListen[i].file, at: 0, keepPosition: flip }).then(function () { emitEvent("listen", { level: card.szListen[i].key }) },
                                                                                     function (e) { card.szPlaying = -1; card.szStatus = card.artistError(e, "It did not play") })
    }
    function szChoose() {
        if (!interactive || pending || !szA.length) return
        szStatus = ""
        var rate = szRates[szSound] || {}
        call("deliver.choose", { cardId: cardId, row: szA, sound: rate.key || "recorded" })
            .then(function () { emitEvent("chosen", { row: card.szA, sound: rate.key }) }, function (e) { card.szStatus = card.artistError(e, "It was not chosen") })
    }

    Item {
        id: szKeys
        objectName: "sizeKeys"
        width: parent.width
        implicitHeight: szColumn.implicitHeight
        activeFocusOnTab: true
        readonly property bool takesKeys: true
        Accessible.role: Accessible.Grouping
        Accessible.name: "Sizes. Keys: A and B show either picture of the comparison, Space flips, 1 to 4 play a sound level"
        Keys.onPressed: (e) => {
            if (e.key === Qt.Key_A) card.szShowB = false
            else if (e.key === Qt.Key_B) card.szShowB = true
            else if (e.key === Qt.Key_Space && card.szCmp) card.szShowB = !card.szShowB
            else if (e.key >= Qt.Key_1 && e.key <= Qt.Key_4 && card.szListen.length) card.szPlay(e.key - Qt.Key_1)
            else { e.accepted = false; return }
            e.accepted = true
        }
        FocusRing { target: szKeys; shown: szKeys.activeFocus && Theme.keyboardFocus }

        ColumnLayout {
            id: szColumn
            width: parent.width
            spacing: Theme.space3

            UiText {   // what was measured, how sure, and the state of the Mac (two reserved lines)
                objectName: "sizeLine"
                Layout.fillWidth: true
                Layout.preferredHeight: Math.ceil(font.pixelSize * 1.35) * 2
                wrapMode: Text.Wrap
                maximumLineCount: 2
                elide: Text.ElideRight
                verticalAlignment: Text.AlignTop
                text: card.szP.line || ""
            }

            Repeater {
                model: card.szRows
                delegate: Rectangle {
                    required property var modelData
                    required property int index
                    objectName: "sizeRow" + index
                    Layout.fillWidth: true
                    Layout.preferredHeight: Theme.controlHeight
                    radius: Theme.radius
                    readonly property bool isA: card.szA === modelData.id
                    readonly property bool isB: card.szB === modelData.id
                    color: isA || isB ? Theme.controlSelected : (rowMouse.containsMouse ? Theme.controlHover : "transparent")
                    RowLayout {
                        anchors.fill: parent
                        anchors.leftMargin: Theme.space3
                        anchors.rightMargin: Theme.space3
                        spacing: Theme.space3
                        UiText { text: parent.parent.isA ? "A" : parent.parent.isB ? "B" : ""; role: "value"; Layout.preferredWidth: 14 }
                        UiText { Layout.fillWidth: true; elide: Text.ElideRight; text: modelData.words }
                        UiText { role: "value"; text: modelData.size; Layout.preferredWidth: modelData.rough ? 96 : 64; horizontalAlignment: Text.AlignRight }
                        UiText { role: "meta"; text: card.szRange(modelData); Layout.preferredWidth: 110; horizontalAlignment: Text.AlignRight; elide: Text.ElideRight }
                        UiText {
                            role: "meta"
                            visible: !!card.szP.chosen && card.szP.chosen.row === modelData.id
                            text: "Chosen"
                        }
                    }
                    MouseArea {
                        id: rowMouse
                        anchors.fill: parent
                        hoverEnabled: true
                        onClicked: { szKeys.forceActiveFocus(); card.szPick(modelData.id) }
                    }
                }
            }
            UiText {
                Layout.fillWidth: true
                role: "meta"
                visible: card.szMeasuring
                text: card.szRows.length ? "Measuring the next size…" : "Measuring…"
            }

            RowLayout {   // the sound levels: size, and listening from the same passage
                Layout.fillWidth: true
                Layout.preferredHeight: Theme.controlHeight
                spacing: Theme.space3
                UiText { text: "Sound"; role: "meta"; Layout.preferredWidth: 44 }
                Segmented {
                    objectName: "sizeSound"
                    enabled: card.szRates.length > 0
                    model: card.szRates.map(function (r) { return { text: r.words + " · " + r.size, tooltip: "The sound " + r.words } })
                    currentIndex: card.szSound
                    onActivated: function (i) { card.szSound = i }
                }
                Item { Layout.fillWidth: true }
                Button {
                    objectName: "sizeListen"
                    small: true
                    icon: "play"
                    text: card.szListen.length ? "Play" : "Listen"
                    enabled: !card.pending && card.szRates.length > 0
                    onClicked: card.szListen.length ? (card.szPlaying >= 0 ? card.szPlay(card.szSound) : card.szPlay(card.szSound)) : card.szListenAll()
                }
            }

            RowLayout {
                Layout.fillWidth: true
                Layout.preferredHeight: Theme.controlHeightSmall
                spacing: Theme.space3
                UiText {   // one reserved line: a problem never moves the buttons
                    Layout.fillWidth: true
                    elide: Text.ElideRight
                    color: card.szStatus ? Theme.danger : Theme.text2
                    text: card.szStatus || (card.szP.condition ? "Measured with the Mac " + card.szP.condition.words + "." : "")
                }
                Button {
                    objectName: "sizeChoose"
                    small: true
                    primary: true
                    text: "Make this one"
                    enabled: card.interactive && !card.pending && card.szA.length > 0 && !card.szMeasuring
                    onClicked: card.szChoose()
                }
            }
            Separator { Layout.fillWidth: true }

            RowLayout {
                Layout.fillWidth: true
                Layout.preferredHeight: Theme.controlHeightSmall
                spacing: Theme.space3
                UiText {
                    Layout.fillWidth: true
                    role: "meta"
                    elide: Text.ElideRight
                    text: card.szA.length && card.szB.length ? "Compare " + card.szWordsOf(card.szA) + " with " + card.szWordsOf(card.szB) + " at actual pixels."
                        : "Click two sizes to compare them at actual pixels."
                }
                Button {
                    objectName: "sizeCompare"
                    small: true
                    text: "Compare"
                    enabled: card.interactive && !card.pending && card.szA.length > 0 && card.szB.length > 0
                    onClicked: card.szCompare()
                }
            }

            // the comparison: one picture at a time, one picture pixel per screen pixel, A / B flipped in place
            ColumnLayout {
                visible: !!card.szCmp
                Layout.fillWidth: true
                spacing: Theme.space2
                RowLayout {
                    Layout.fillWidth: true
                    spacing: Theme.space3
                    Segmented {
                        objectName: "sizeFlip"
                        model: card.szCmp ? [{ text: "A · " + card.szCmp.a.words + " · " + (card.szCmp.a.size || ""), tooltip: "Key A" },
                                             { text: "B · " + card.szCmp.b.words + " · " + (card.szCmp.b.size || ""), tooltip: "Key B" }] : []
                        currentIndex: card.szShowB ? 1 : 0
                        onActivated: function (i) { card.szShowB = i === 1 }
                    }
                    Item { Layout.fillWidth: true }
                    Button {
                        objectName: "sizeScreen"
                        small: true
                        visible: !!card.szCmp && !!((card.szShowB ? card.szCmp.b : card.szCmp.a).screen)
                        text: card.szScreen ? "Its own pixels" : "As on a full-size screen"
                        onClicked: card.szScreen = !card.szScreen
                    }
                }
                Flickable {
                    id: szView
                    objectName: "sizePicture"
                    Layout.fillWidth: true
                    readonly property var shown: card.szCmp ? (card.szShowB ? card.szCmp.b : card.szCmp.a) : null
                    readonly property string src: shown ? ((card.szScreen && shown.screen) ? shown.screen : shown.crop) : ""
                    Layout.preferredHeight: Math.min(szImg.height, 300)
                    interactive: contentWidth > width || contentHeight > height
                    contentWidth: szImg.width
                    contentHeight: szImg.height
                    clip: true
                    Image {
                        id: szImg
                        objectName: "sizeImage"
                        source: szView.src ? "file://" + szView.src : ""
                        cache: false
                        smooth: false
                        // one picture pixel per device pixel: the whole point of this view
                        width: implicitWidth / Screen.devicePixelRatio
                        height: implicitHeight / Screen.devicePixelRatio
                    }
                    Rectangle {   // the label is in the picture, not only beside it
                        x: Theme.space2; y: Theme.space2
                        color: Theme.scrim; radius: Theme.radiusSmall
                        width: szLabel.implicitWidth + Theme.space2 * 2; height: szLabel.implicitHeight + Theme.space
                        visible: !!szView.shown
                        UiText {
                            id: szLabel
                            anchors.centerIn: parent
                            color: Theme.textOnPicture
                            text: szView.shown ? (card.szShowB ? "B · " : "A · ") + szView.shown.words + (card.szScreen && szView.shown.screen ? " · as on a full-size screen" : " · actual pixels") : ""
                        }
                    }
                }
                UiText {
                    objectName: "sizeCompareLine"
                    Layout.fillWidth: true
                    role: "meta"
                    wrapMode: Text.Wrap
                    maximumLineCount: 2
                    text: card.szCmp ? card.szCmp.line : ""
                }
            }

        }
    }
}
