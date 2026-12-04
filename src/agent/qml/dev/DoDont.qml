/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import QtQuick.Layouts
import ".."
import "../controls"

// The do / don't examples of src/agent/DESIGN.md (rendered to dev/doc/*.png). Each pair is pairHeight tall, so the
// render can be cut into one picture per pair. The "don't" halves break the rules on purpose: they are the only place
// where literal colours and sizes are allowed.
Rectangle {
    id: d
    color: Theme.canvas
    readonly property int pairHeight: 250
    readonly property int panelWidth: 380
    readonly property string assets: Qt.resolvedUrl("assets/")
    implicitWidth: 2 * panelWidth + 3 * Theme.space6
    implicitHeight: pairHeight * 5

    component Panel: Rectangle {
        property bool good: true
        property string note: ""
        default property alias inner: box.data
        width: d.panelWidth; height: d.pairHeight - 2 * Theme.space5
        color: Theme.panel; radius: Theme.radius
        border.width: Theme.focusWidth; border.color: good ? Theme.ok : Theme.danger
        UiText { x: Theme.space4; y: Theme.space3; role: "title"; text: parent.good ? "Do" : "Don't"; color: parent.good ? Theme.ok : Theme.danger }
        Item { id: box; x: Theme.space4; y: Theme.space7 + Theme.space2; width: parent.width - 2 * Theme.space4; height: parent.height - Theme.space7 * 3 }
        UiText { x: Theme.space4; anchors.bottom: parent.bottom; anchors.bottomMargin: Theme.space3; width: parent.width - 2 * Theme.space4
                 wrapMode: Text.Wrap; elide: Text.ElideNone; text: parent.note; color: Theme.text2 }
    }
    component Pair: Row { spacing: Theme.space6; x: Theme.space6; height: d.pairHeight; topPadding: Theme.space5 }

    Column {
        // 1. chrome next to pictures
        Pair {
            Panel { note: "Neutral grey chrome; the yellow outline marks the chosen picture."
                Row { spacing: Theme.space2
                    Repeater { model: 3; FrameImage { width: 110; source: d.assets + "frame_" + index + ".jpg"; selected: index === 1 } } } }
            Panel { good: false; note: "Tinted panels and an accent ring around a picture shift how its colour is judged."
                Rectangle { width: parent.width; height: 80; color: "#2a2550"; radius: 4
                    Row { x: 6; y: 8; spacing: 8
                        Repeater { model: 3; Rectangle { width: 106; height: 62; color: "transparent"; border.width: index === 1 ? 3 : 0; border.color: "#6d6af0"
                            Image { anchors.fill: parent; anchors.margins: 3; source: d.assets + "frame_" + index + ".jpg"; fillMode: Image.PreserveAspectCrop } } } } } }
        }
        // 2. type size
        Pair {
            Panel { note: "Labels and values at 11, the agent's prose at 13: legible at 1x on the external display."
                Column { spacing: Theme.space1; width: parent.width
                    KeyValueRow { width: parent.width; key: "Frame rate"; value: "23.976p"; by: "agent" }
                    KeyValueRow { width: parent.width; key: "Loudness"; value: "−23.1 LUFS" }
                    UiText { role: "agent"; width: parent.width; text: "I normalised the dialogue clips." } } }
            Panel { good: false; note: "9 px grey on grey: unreadable at 1x, and the agent's voice gets lost."
                Column { spacing: 2
                    Text { text: "FRAME RATE  23.976p"; color: "#666666"; font.pixelSize: 9 }
                    Text { text: "LOUDNESS  −23.1 LUFS"; color: "#666666"; font.pixelSize: 9 }
                    Text { text: "I normalised the dialogue clips."; color: "#888888"; font.pixelSize: 10 } } }
        }
        // 3. finished cards
        Pair {
            Panel { note: "A finished card collapses to one line that says what happened: the session reads as a decision log."
                Column { width: parent.width; spacing: Theme.space2
                    CardFrame { width: parent.width; kind: "trim"; title: "Trim · cut 7"; cardState: "done"; animateAppear: false
                                summary: "Moved the cut 3 frames earlier"; Item { width: 1; height: 40 } }
                    CardFrame { width: parent.width; kind: "audio"; title: "Audio levels"; cardState: "done"; animateAppear: false
                                summary: "Normalised 14 clips to −23 LUFS"; Item { width: 1; height: 40 } } } }
            Panel { good: false; note: "Every finished card left open, titled by its kind: the history is a wall of panels."
                Column { width: parent.width; spacing: Theme.space2
                    CardFrame { width: parent.width; kind: "trim"; title: "Trim"; cardState: "live"; animateAppear: false; expanded: true
                                Item { width: 1; height: 26 } }
                    CardFrame { width: parent.width; kind: "audio"; title: "Audio"; cardState: "live"; animateAppear: false; expanded: true
                                Item { width: 1; height: 10 } } } }
        }
        // 4. wording
        Pair {
            Panel { note: "Sentence case, plain words, the outcome first."
                Column { spacing: Theme.space3
                    Row { spacing: Theme.space3; Button { text: "Merge"; variant: "primary" } Button { text: "Preview" } Button { text: "Discard"; variant: "destructive" } }
                    UiText { role: "agent"; text: "The proposal is ready. The original is untouched." } } }
            Panel { good: false; note: "Title Case, jargon and exclamation marks."
                Column { spacing: Theme.space3
                    Row { spacing: Theme.space3; Button { text: "Commit Changes!"; variant: "primary" } Button { text: "Run Diff" } Button { text: "Nuke" } }
                    UiText { role: "agent"; text: "Awesome! Proposal Generated Successfully!!" } } }
        }
        // 5. accent use
        Pair {
            Panel { note: "Accent only on the active control and focus; one primary action per card."
                Column { spacing: Theme.space2; width: parent.width
                    Slider { width: parent.width; label: "Exposure"; from: -2; to: 2; value: 0.3; demoState: "focus" }
                    Slider { width: parent.width; label: "Contrast"; from: -1; to: 1; value: 0.1 }
                    Row { spacing: Theme.space3; Button { text: "Apply"; variant: "primary" } Button { text: "Refine" } } } }
            Panel { good: false; note: "Accent everywhere: nothing stands out, and it competes with the pictures."
                Column { spacing: 6; width: parent.width
                    Rectangle { width: parent.width; height: 22; color: "#6d6af0"; radius: 3; Text { x: 6; anchors.verticalCenter: parent.verticalCenter; text: "Exposure  +0.30"; color: "white"; font.pixelSize: 11 } }
                    Rectangle { width: parent.width; height: 22; color: "#6d6af0"; radius: 3; Text { x: 6; anchors.verticalCenter: parent.verticalCenter; text: "Contrast  +0.10"; color: "white"; font.pixelSize: 11 } }
                    Row { spacing: Theme.space3; Button { text: "Apply"; variant: "primary" } Button { text: "Refine"; variant: "primary" } Button { text: "Adjust"; variant: "primary" } } } }
        }
    }
}
