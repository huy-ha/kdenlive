/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import QtQuick.Layouts
import ".."
import "../controls"

// checks: what the assistant noticed in the footage by itself (README 18). ONE card per batch, quiet: a line, then one
// row per finding (a sentence that says what and where); a row opens to its evidence (the cut before / after, the
// steadied preview, the levels) and offers the fix, Not now and Always do this. What fixed itself is listed under
// "Took care of" with its own Undo. The posting tool (FootageChecks, checks.cpp) keeps the rows' truth; the card only
// calls checks.decide and shows the status it returns.
// payload:
//   line         the one line ("I noticed two things in the picnic; they're here when you want them.")
//   findings     [{id, kind, sentence, where, status, fixLabel, canFix, canUndo, evidence: {kind, before, after, gif, rows}, numbers}]
//   tookCareOf   the same shape, status auto | auto-pending | auto-undone
// ui: {open: {findingId: true}}
CardFrame {
    id: card
    readonly property var p: payload || ({})
    readonly property var rows: p.findings || []
    readonly property var took: p.tookCareOf || []
    readonly property var openRows: ui && ui.open ? ui.open : ({})
    property string errorText: ""
    property string busyId: ""

    title: "Noticed"
    icon: "sparkle"
    pinnable: false
    summary: p.line || ""

    function isOpen(id) { return openRows[id] === true }
    function toggle(id) {
        var o = {}
        for (var k in openRows) o[k] = openRows[k]
        o[id] = !isOpen(id)
        saveUi({ open: o })
    }
    function decide(id, what) {
        if (busyId.length) return
        busyId = id; errorText = ""
        call("checks.decide", { id: id, "do": what }).then(function () { card.busyId = "" },
            function (e) { card.busyId = ""; card.errorText = "That didn't work: " + e + "." })
    }
    function statusLine(f) {
        switch (f.status) {
        case "done": return f.kind === "levels" ? "Evened." : f.kind === "shake" ? "Steadied." : f.kind === "match" ? "Matched." : "Done."
        case "declined": return "Not now. I won't bring it up again unless the shot changes."
        case "undone": return "Taken back."
        case "auto": return "Taken care of."
        case "auto-pending": return "I'll take care of it when you pause."
        case "auto-undone": return "Taken back."
        }
        return ""
    }
    function levelText(r) {
        return "Now " + Number(r.before).toFixed(1) + ", with the fix " + Number(r.after).toFixed(1)
               + (r.cut !== undefined ? " (the rest of the cut " + Number(r.cut).toFixed(1) + ")" : "")
    }

    ColumnLayout {
        width: parent.width
        spacing: Theme.space3

        UiText {
            Layout.fillWidth: true
            role: "label"
            color: Theme.text2
            wrapMode: Text.Wrap
            text: card.p.line || ""
        }

        Repeater {
            model: card.rows
            delegate: ColumnLayout {
                id: row
                required property var modelData
                readonly property var f: modelData
                readonly property bool open: card.isOpen(f.id)
                readonly property var ev: f.evidence || ({})
                readonly property bool answered: f.status !== "ready"
                Layout.fillWidth: true
                spacing: Theme.space2

                RowLayout {
                    Layout.fillWidth: true
                    spacing: Theme.space3
                    Rectangle {
                        Layout.preferredWidth: Theme.space2; Layout.preferredHeight: Theme.space2
                        Layout.alignment: Qt.AlignTop
                        Layout.topMargin: Theme.space2
                        radius: width / 2
                        color: row.answered ? Theme.text3 : Theme.agentMark
                    }
                    UiText {
                        Layout.fillWidth: true
                        wrapMode: Text.Wrap
                        color: row.answered ? Theme.text3 : Theme.textPrimary
                        text: row.f.sentence + (row.f.where ? "  " : "")
                    }
                    Button {
                        variant: "quiet"
                        small: true
                        text: row.open ? "Hide" : "Look"
                        icon: row.open ? "chevron-down" : "chevron-right"
                        onClicked: card.toggle(row.f.id)
                    }
                }

                // the evidence: the same picture the fix makes (before / after at the cut, or the frame)
                GridLayout {
                    visible: row.open && !!row.ev.before
                    Layout.fillWidth: true
                    columns: card.narrow ? 1 : 2
                    columnSpacing: Theme.space3
                    rowSpacing: Theme.space2
                    ColumnLayout {
                        Layout.fillWidth: true
                        spacing: Theme.space1
                        UiText { role: "meta"; text: row.ev.kind === "cut" ? "At the cut now" : "Now" }
                        FrameImage {
                            Layout.fillWidth: true
                            aspect: row.ev.kind === "cut" ? 32 / 9 : 16 / 9
                            fill: false
                            source: row.open && row.ev.before ? "file://" + row.ev.before : ""
                        }
                    }
                    ColumnLayout {
                        Layout.fillWidth: true
                        spacing: Theme.space1
                        UiText { role: "meta"; text: "With the fix" }
                        FrameImage {
                            Layout.fillWidth: true
                            aspect: row.ev.kind === "cut" ? 32 / 9 : 16 / 9
                            fill: false
                            source: row.open && row.ev.after ? "file://" + row.ev.after : ""
                        }
                    }
                }
                ColumnLayout {   // the steadied preview of the worst two seconds: now on the left, steadied on the right
                    visible: row.open && !!row.ev.gif
                    Layout.fillWidth: true
                    spacing: Theme.space1
                    UiText { role: "meta"; text: "The shakiest two seconds: now, and steadied" }
                    AnimatedImage {
                        Layout.fillWidth: true
                        Layout.preferredHeight: Math.round(width * 9 / 32)
                        fillMode: Image.PreserveAspectFit
                        playing: row.open && card.inView
                        source: row.open && row.ev.gif ? "file://" + row.ev.gif : ""
                    }
                }
                Repeater {
                    model: row.open && row.ev.rows ? row.ev.rows : []
                    delegate: UiText {
                        required property var modelData
                        Layout.fillWidth: true
                        role: "meta"
                        wrapMode: Text.Wrap
                        text: card.levelText(modelData)
                    }
                }

                // the answer: buttons while it waits, then one line in the same place (the row keeps its height)
                Item {
                    Layout.fillWidth: true
                    Layout.preferredHeight: Theme.rowHeight
                    visible: row.open || row.answered
                    RowLayout {
                        anchors.fill: parent
                        spacing: Theme.space3
                        visible: !row.answered
                        Button {
                            visible: row.f.canFix
                            primary: true
                            small: true
                            text: row.f.fixLabel || "Fix it"
                            busy: card.busyId === row.f.id
                            enabled: card.interactive && !card.busyId.length
                            tooltip: "Apply exactly what is shown; one step of your undo"
                            onClicked: card.decide(row.f.id, "fix")
                        }
                        Button {
                            small: true
                            text: "Not now"
                            enabled: card.interactive && !card.busyId.length
                            onClicked: card.decide(row.f.id, "not_now")
                        }
                        Button {
                            visible: row.f.canFix
                            variant: "quiet"
                            small: true
                            text: "Always do this"
                            enabled: card.interactive && !card.busyId.length
                            tooltip: "Fix this kind of thing by itself from now on; each one is listed with its own undo"
                            onClicked: card.decide(row.f.id, "always")
                        }
                        Item { Layout.fillWidth: true }
                    }
                    RowLayout {
                        anchors.fill: parent
                        spacing: Theme.space3
                        visible: row.answered
                        UiText { Layout.fillWidth: true; role: "meta"; elide: Text.ElideRight; text: card.statusLine(row.f) }
                        Button {
                            visible: row.f.status === "done" && row.f.canUndo
                            small: true
                            icon: "undo"
                            text: "Undo"
                            enabled: card.interactive && !card.busyId.length
                            onClicked: card.decide(row.f.id, "undo")
                        }
                    }
                }
            }
        }

        // what fixed itself (sound hygiene, or a kind the artist said "always" to): each with its own Undo
        UiText {
            visible: card.took.length > 0
            role: "meta"
            text: "Took care of"
        }
        Repeater {
            model: card.took
            delegate: RowLayout {
                id: trow
                required property var modelData
                Layout.fillWidth: true
                Layout.preferredHeight: Theme.rowHeight
                spacing: Theme.space3
                UiText {
                    Layout.fillWidth: true
                    elide: Text.ElideRight
                    color: trow.modelData.status === "auto-undone" ? Theme.text3 : Theme.text2
                    text: trow.modelData.done || ((trow.modelData.fixLabel || "Fixed") + ": " + trow.modelData.sentence)
                }
                Button {
                    visible: trow.modelData.status === "auto" && trow.modelData.canUndo
                    small: true
                    icon: "undo"
                    text: "Undo"
                    enabled: card.interactive && !card.busyId.length
                    onClicked: card.decide(trow.modelData.id, "undo")
                }
                UiText { visible: trow.modelData.status !== "auto"; role: "meta"; text: card.statusLine(trow.modelData) }
            }
        }

        UiText { Layout.fillWidth: true; visible: card.errorText.length > 0; color: Theme.danger; wrapMode: Text.Wrap; text: card.errorText }
    }
}
