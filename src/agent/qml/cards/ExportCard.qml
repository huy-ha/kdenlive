/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import QtQuick.Layouts
import ".."
import "../controls"

// export: sharing the film from the chat (README section 15). Posted by export.plan (the chat agent's words, /share,
// the toolbar's Share in the Chat workspace). Says what will be made, how big and how long (measured on a short
// sample), where (in film words) and warns when the disk cannot hold it; Export starts it in the background (shot n of
// m, time left), Stop keeps the finished shots, Resume goes on; at the end one line says what the check found, with one
// button to show it in the Finder and one to play it. Every row keeps its height in every phase.
// payload:
//   jobId, what ("cut" | "clips"), whatWords, preset ("keeping" | "sending" | "master"), request (export.plan's args),
//   phase (planning | ready | running | stopped | done | problem | failed), line, warning, check, where, progress 0..1,
//   n, total, made [{name, ok, check}], details (failed: the raw cause, shown only behind Details)
//   sizes {measuring | keeping/sending/master: {size, time}} (each choice's size measured on this film; deliver.py presets)
//   preset "deliver": a deliverable chosen on the size card or named in words; presetWords says which ("1080p high · sound 96k")
CardFrame {
    id: card
    readonly property var p: payload || ({})
    readonly property string exPhase: p.phase || "planning"
    readonly property bool exRunning: exPhase === "running"
    readonly property bool exFinished: exPhase === "done" || exPhase === "problem"
    readonly property var exMade: p.made || []
    readonly property var exRequest: p.request || ({})
    readonly property bool exNamed: !!(exRequest.shoot || exRequest.clipIds || exRequest.all)
    readonly property var exPresets: ["keeping", "sending", "master"]
    readonly property bool exDeliver: p.preset === "deliver"
    // [deliver] size (and time) of each choice, measured on this film: "measuring" first, then the numbers
    readonly property var exSizes: p.sizes || ({})
    function exSizeOf(k) {
        if (exSizes.measuring) return " · measuring"
        var s = exSizes[k]
        return s && s.size ? " · " + (s.error > 30 ? "roughly " : s.error > 5 ? "about " : "") + s.size : ""
    }
    // a spread above 30 % reads as a rough guess, never as an absurd percentage
    function exSpread(s) { return !s || s.error <= 5 ? "" : s.error <= 30 ? "; the size within about " + s.error + " %" : "; the size is a rough guess" }
    property string exStatus: ""
    property bool exDetails: false   // the raw cause of a failure, in the line's place (never moves anything)

    title: "Export"
    icon: "film"
    subtitle: (p.whatWords || "") + (p.presetWords ? " · " + p.presetWords : "")
    pinnable: true
    summary: exFinished ? (exPhase === "done" ? "Made: " : "Made, with a problem: ") + (p.whatWords || "") + ", " + (p.presetWords || "")
           : exPhase === "stopped" ? "Stopped: " + (p.whatWords || "")
           : (p.whatWords || "") + ", " + (p.presetWords || "")

    function exReplan(patch) {
        if (!interactive || pending || exRunning) return
        exStatus = ""
        var a = {}
        for (var k in exRequest) a[k] = exRequest[k]
        for (var k2 in patch) a[k2] = patch[k2]
        a.cardId = cardId
        call("export.plan", a).then(function () { emitEvent("changed", patch) },
                                    function (e) { card.exStatus = card.artistError(e, "That could not be changed") })
    }
    function exStart() {
        if (!interactive || pending || exRunning) return
        exStatus = ""
        call("export.start", { jobId: p.jobId }).then(function (r) { emitEvent(r.resumed ? "resumed" : "started", {}) },
                                                     function (e) { card.exStatus = card.artistError(e, "It did not start") })
    }
    function exStop() {
        if (pending || !exRunning) return
        call("export.stop", { jobId: p.jobId }).then(function () { emitEvent("stopped", {}) },
                                                    function (e) { card.exStatus = card.artistError(e, "It did not stop") })
    }
    function exShow(play) {
        if (pending || !exMade.length) return
        exStatus = ""
        call("export.show", { jobId: p.jobId, play: play }).then(function () { emitEvent(play ? "play" : "show", {}) },
                                                              function (e) { card.exStatus = card.artistError(e, "It did not open") })
    }

    // a card from an earlier session that was exporting: export.status finds the real state (the state file and the
    // process) and brings this card to it (stopped, done or failed, with Resume where it can go on)
    Component.onCompleted: {
        if (exRunning && p.jobId)
            backgroundCall("export.status", { jobId: p.jobId }).then(function (r) {
                if (r.state === "running" || typeof chat === "undefined" || !chat || !cardId.length || card.exPhase !== "running")
                    return
                var ph = r.state === "done" ? "done" : r.state === "failed" ? "failed" : "stopped"
                chat.updateCard(cardId, { phase: ph, line: r.line || "Stopped when the app closed. The finished ones are kept; Resume goes on.",
                                          made: r.made || [] }, "live")
            }, function () {})
    }

    ColumnLayout {
        width: parent.width
        spacing: Theme.space3

        RowLayout {
            Layout.fillWidth: true
            Layout.preferredHeight: Theme.controlHeight
            spacing: Theme.space3
            UiText { text: "What"; role: "meta"; Layout.preferredWidth: 44 }
            Segmented {
                id: whatSeg
                objectName: "exportWhat"
                visible: !card.exNamed
                enabled: card.interactive && !card.exRunning && !card.pending
                model: [{ text: "The cut", tooltip: "One film of the cut" }, { text: "Its shots", tooltip: "Every shot of the cut, whole, each on its own" }]
                currentIndex: card.p.what === "clips" ? 1 : 0
                onActivated: function (i) { card.exReplan({ what: i === 1 ? "clips" : "cut" }) }
            }
            UiText {
                Layout.fillWidth: true
                visible: card.exNamed
                elide: Text.ElideRight
                text: card.p.whatWords || ""
            }
            Item { Layout.fillWidth: !card.exNamed; visible: !card.exNamed }
        }

        RowLayout {
            Layout.fillWidth: true
            Layout.preferredHeight: Theme.controlHeight
            spacing: Theme.space3
            UiText { text: "How"; role: "meta"; Layout.preferredWidth: 44 }
            Segmented {
                id: howSeg
                objectName: "exportHow"
                visible: !card.exDeliver
                enabled: card.interactive && !card.exRunning && !card.pending
                model: [{ text: "For keeping" + card.exSizeOf("keeping"), tooltip: "Full quality, each shot its own frame, the camera's sound exactly as recorded" + (card.exSizes.keeping ? "; about " + card.exSizes.keeping.time + card.exSpread(card.exSizes.keeping) : "") },
                        { text: "For sending" + card.exSizeOf("sending"), tooltip: "Smaller, quick to send" + (card.exSizes.sending ? "; about " + card.exSizes.sending.time + card.exSpread(card.exSizes.sending) : "") },
                        { text: "Master" + card.exSizeOf("master"), tooltip: "The highest quality, very large" + (card.exSizes.master ? "; about " + card.exSizes.master.time + card.exSpread(card.exSizes.master) : "") }]
                currentIndex: Math.max(0, card.exPresets.indexOf(card.p.preset || "keeping"))
                onActivated: function (i) { card.exReplan({ preset: card.exPresets[i] }) }
            }
            UiText {
                Layout.fillWidth: true
                role: "meta"
                elide: Text.ElideRight
                text: card.exDeliver ? (card.p.presetWords || "") + ": made at this size in one go, with the sound you chose."
                    : card.p.preset === "sending" ? "Smaller, quick to send."
                    : card.p.preset === "master" ? "The highest quality; very large."
                    : "Full quality; the camera's sound exactly as recorded."
            }
        }

        // [denoise] "clean up the noise": only the artist's click (never set by itself); export.plan re-measures the
        // size and the time with it (export.py: a cleaned picture is smaller and slower to make)
        RowLayout {
            Layout.fillWidth: true
            Layout.preferredHeight: Theme.controlHeight
            spacing: Theme.space3
            UiText { text: "Noise"; role: "meta"; Layout.preferredWidth: 44 }
            Segmented {
                id: noiseSeg
                objectName: "exportNoise"
                readonly property var words: ["off", "a little", "medium", "strong"]
                enabled: card.interactive && !card.exRunning && !card.pending
                model: [{ text: "As shot", tooltip: "The picture as the camera recorded it" },
                        { text: "Clean a little", tooltip: "Calms the fine noise of night or high-gain takes, keeps every detail" },
                        { text: "Medium", tooltip: "Cleaner shadows; the finest texture softens a little" },
                        { text: "Strong", tooltip: "For very noisy takes; smooth, some texture lost" }]
                currentIndex: Math.max(0, words.indexOf(card.exRequest.noise || "off"))
                onActivated: function (i) { card.exReplan({ noise: words[i] }) }
            }
            Item { Layout.fillWidth: true }
        }

        UiText {   // what, how big, how long, where; then shot n of m and the time left; then the outcome
            id: lineText
            objectName: "exportLine"
            Layout.fillWidth: true
            Layout.preferredHeight: Math.ceil(font.pixelSize * 1.35) * 2
            wrapMode: Text.Wrap
            maximumLineCount: 2
            elide: Text.ElideRight
            verticalAlignment: Text.AlignTop
            text: card.exDetails && card.p.details ? card.p.details : (card.p.line || "")
        }

        ProgressBar {
            objectName: "exportProgress"
            Layout.fillWidth: true
            opacity: card.exPhase === "planning" || card.exPhase === "ready" ? 0.35 : 1
            indeterminate: card.exPhase === "planning" && card.inView
            value: card.p.progress || 0
            tone: card.exPhase === "problem" || card.exPhase === "failed" ? "danger" : "neutral"
        }

        UiText {   // one reserved line: the disk warning, the check, or a problem
            objectName: "exportCheck"
            Layout.fillWidth: true
            elide: Text.ElideRight
            color: card.p.warning || card.exPhase === "problem" ? Theme.danger : Theme.text2
            text: card.p.warning ? card.p.warning
                : card.exFinished ? (card.p.check || "")
                : card.exPhase === "failed" ? "Nothing half made is left; the finished ones are kept."
                : card.p.where ? "Goes to " + card.p.where + "." : ""
        }

        UiText {
            Layout.fillWidth: true
            role: "meta"
            elide: Text.ElideRight
            text: card.exFinished ? "In " + (card.p.where || "your Movies") + "."
                : "Made from the film as it is when you press Export; later changes are not in it."
        }

        RowLayout {
            Layout.fillWidth: true
            Layout.preferredHeight: Theme.controlHeightSmall
            spacing: Theme.space3
            UiText {   // one reserved line: a problem never moves the buttons
                Layout.fillWidth: true
                elide: Text.ElideRight
                color: Theme.danger
                text: card.exStatus
            }
            Button {
                objectName: "exportDetails"
                small: true
                text: card.exDetails ? "Hide details" : "Details"
                visible: card.exPhase === "failed" && !!card.p.details
                onClicked: card.exDetails = !card.exDetails
            }
            Button {
                objectName: "exportShow"
                small: true
                text: "Show in Finder"
                visible: card.exMade.length > 0
                enabled: !card.pending
                onClicked: card.exShow(false)
            }
            Button {
                objectName: "exportPlay"
                small: true
                icon: "play"
                text: "Play"
                visible: card.exMade.length > 0
                enabled: !card.pending
                onClicked: card.exShow(true)
            }
            Button {
                objectName: "exportStop"
                small: true
                text: "Stop"
                visible: card.exRunning
                enabled: !card.pending
                onClicked: card.exStop()
            }
            Button {
                objectName: "exportStart"
                small: true
                primary: true
                visible: !card.exRunning && !card.exFinished
                text: card.exPhase === "stopped" || card.exPhase === "failed" ? "Resume" : "Export"
                busy: card.pending
                enabled: card.interactive && !card.pending
                onClicked: card.exStart()
            }
        }
    }
}
