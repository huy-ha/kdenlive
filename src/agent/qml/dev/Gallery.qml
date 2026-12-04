/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import QtQuick.Layouts
import ".."
import "../controls"
import "../controls/Icons.js" as Icons

// The design system gallery: every token, every control in every state, and sample cards.
//   agentic/dev/qml-preview.sh src/agent/qml/dev/Gallery.qml --size 1180x2900 --out /tmp/gallery.png
// The pictures in dev/assets are synthetic (generated gradients), never footage.
Rectangle {
    id: g
    color: Theme.canvas
    implicitWidth: 1180
    implicitHeight: page.implicitHeight + 2 * Theme.space7
    width: parent ? parent.width : implicitWidth
    height: parent ? parent.height : implicitHeight
    readonly property string assets: Qt.resolvedUrl("assets/")

    component Cell: Column {
        property string caption: ""
        default property alias inner: holder.data
        spacing: Theme.space2
        Item { id: holder; width: childrenRect.width; height: childrenRect.height }
        UiText { role: "meta"; text: parent.caption }
    }
    component Swatch: Column {
        property color c
        property string n
        spacing: Theme.space1
        Rectangle { width: 92; height: 36; radius: Theme.radiusSmall; color: parent.c; border.width: Theme.borderWidth; border.color: Theme.hairlineStrong }
        UiText { role: "label"; text: parent.n }
        UiText { role: "meta"; text: String(parent.c) }
    }
    component Sec: SectionHeader { Layout.fillWidth: true; Layout.topMargin: Theme.space5 }

    ColumnLayout {
        id: page
        x: Theme.space7; y: Theme.space7
        width: g.width - 2 * Theme.space7
        spacing: Theme.space5

        UiText { text: "Chat front end · design system"; color: Theme.textPrimary; font.pixelSize: Theme.fontSizeTitle; font.weight: Theme.fontWeightBold }
        UiText { role: "agent"; Layout.fillWidth: true; color: Theme.text2
                 text: "Inspector-dense base with grafts from Conversational-calm and Workbench-hybrid. Neutral grey chrome, accent only on active controls and focus, yellow for picture selection, red-orange for the skimmer, amber for warnings." }

        // ------------------------------------------------------------ tokens
        Sec { text: "Surfaces" }
        Flow { Layout.fillWidth: true; spacing: Theme.space4
            Swatch { c: Theme.well; n: "well" } Swatch { c: Theme.canvas; n: "canvas" } Swatch { c: Theme.panel; n: "panel" }
            Swatch { c: Theme.panelAlt; n: "panelAlt" } Swatch { c: Theme.bar; n: "bar" } Swatch { c: Theme.control; n: "control" }
            Swatch { c: Theme.controlHover; n: "controlHover" } Swatch { c: Theme.controlSelected; n: "controlSelected" }
            Swatch { c: Theme.hairlineStrong; n: "hairlineStrong" }
        }
        Sec { text: "Text and meaning" }
        Flow { Layout.fillWidth: true; spacing: Theme.space4
            Swatch { c: Theme.textPrimary; n: "textPrimary" } Swatch { c: Theme.textAgent; n: "textAgent" } Swatch { c: Theme.text2; n: "text2" }
            Swatch { c: Theme.text3; n: "text3" } Swatch { c: Theme.accent; n: "accent (controls)" } Swatch { c: Theme.select; n: "select (pictures)" }
            Swatch { c: Theme.skimmer; n: "skimmer" } Swatch { c: Theme.warn; n: "warn" } Swatch { c: Theme.danger; n: "danger" }
            Swatch { c: Theme.ok; n: "ok" } Swatch { c: Theme.agentMark; n: "agentMark" } Swatch { c: Theme.userMark; n: "userMark" }
        }
        Sec { text: "Type"; detail: "system font; 11 minimum for labels and values, 10 only for tertiary meta" }
        Flow { Layout.fillWidth: true; spacing: Theme.space7
            UiText { role: "title"; text: "Card title 12 semibold" }
            UiText { role: "body"; text: "Conversation 13" }
            UiText { role: "agent"; text: "Agent prose 13" }
            UiText { role: "label"; text: "Label 11" }
            UiText { role: "value"; text: "Value 11  01:12:09:14  +0.35" }
            UiText { role: "meta"; text: "Meta 10 (tertiary only)" }
            UiText { role: "mono"; text: "grade.options 11 mono" }
            SectionHeader { width: 160; text: "Section label" }
        }

        // ------------------------------------------------------------ icons
        Sec { text: "Icons"; detail: "original line icons on a 16 grid (Icons.js); the first row marks the card kinds" }
        Flow {
            Layout.fillWidth: true; spacing: Theme.space2
            Repeater {
                model: Icons.names()
                Column {
                    width: 84; spacing: Theme.space1
                    Rectangle { width: 84; height: 32; radius: Theme.radiusSmall; color: index < 11 ? Theme.bar : Theme.panel
                        Icon { anchors.centerIn: parent; name: modelData; size: Theme.iconSizeLarge; color: Theme.textPrimary } }
                    UiText { role: "meta"; width: 84; horizontalAlignment: Text.AlignHCenter; text: modelData }
                }
            }
        }

        // ------------------------------------------------------------ buttons
        Sec { text: "Buttons"; detail: "rest · hover · pressed · focus · disabled · busy" }
        GridLayout {
            columns: 7; columnSpacing: Theme.space6; rowSpacing: Theme.space4
            Repeater {
                model: ["default", "primary", "quiet", "destructive"]
                delegate: Item {
                    readonly property string v: modelData
                    Layout.columnSpan: 7; Layout.fillWidth: true; implicitHeight: r.implicitHeight
                    Row { id: r; spacing: Theme.space6
                        UiText { width: 80; text: v; height: Theme.controlHeight }
                        Button { variant: v; text: v === "destructive" ? "Discard" : v === "primary" ? "Merge" : "Preview" }
                        Button { variant: v; text: "Hover"; demoState: "hover" }
                        Button { variant: v; text: "Pressed"; demoState: "pressed" }
                        Button { variant: v; text: "Focused"; demoState: "focus" }
                        Button { variant: v; text: "Disabled"; enabled: false }
                        Button { variant: v; text: "Busy state"; busy: true }
                        Button { variant: v; text: "Pick neutral"; icon: "eyedropper" }
                    }
                }
            }
        }
        Row { spacing: Theme.space6
            Cell { caption: "IconButton"; IconButton { icon: "pin"; tooltip: "Pin" } }
            Cell { caption: "hover"; IconButton { icon: "play"; demoState: "hover" } }
            Cell { caption: "checked"; IconButton { icon: "pinned"; checked: true } }
            Cell { caption: "focus"; IconButton { icon: "more"; demoState: "focus" } }
            Cell { caption: "disabled"; IconButton { icon: "discard"; enabled: false } }
            Cell { caption: "nudge row (small)"; Row { spacing: Theme.space1
                Button { small: true; text: "−5" } Button { small: true; text: "−1" }
                NumberField { width: 84; value: 0; step: 1; decimals: 0; format: function (v) { return "01:12:09:14" } }
                Button { small: true; text: "+1" } Button { small: true; text: "+5" } } }
        }

        // ------------------------------------------------------------ selection controls
        Sec { text: "Segmented · toggle · disclosure · chips" }
        Row { spacing: Theme.space6
            Cell { caption: "Segmented"; Segmented { model: ["Shot", "Scene", "Option"]; currentIndex: 1 } }
            Cell { caption: "focus"; Segmented { model: ["Roll", "Ripple out", "Ripple in"]; demoState: "focus" } }
            Cell { caption: "loudness targets"; Segmented { model: ["−14 web", "−16 mobile", "−23 broadcast"]; currentIndex: 2 } }
            Cell { caption: "icons"; Segmented { iconOnly: true; model: [{ icon: "grid", tooltip: "Grid" }, { icon: "list", tooltip: "List" }] } }
            Cell { caption: "disabled"; Segmented { model: ["Shot", "Scene"]; enabled: false } }
        }
        Row { spacing: Theme.space6
            Cell { caption: "Toggle off"; Toggle {} }
            Cell { caption: "on"; Toggle { checked: true } }
            Cell { caption: "focus"; Toggle { checked: true; demoState: "focus" } }
            Cell { caption: "disabled"; Toggle { enabled: false; checked: true } }
            Cell { caption: "with label"; Toggle { text: "Normalise"; checked: true } }
            Cell { caption: "Disclosure"; Disclosure { text: "Three-way balance"; detail: "neutral" } }
            Cell { caption: "open"; Disclosure { text: "Details"; expanded: true } }
        }
        Flow { Layout.fillWidth: true; spacing: Theme.space3
            Chip { text: "3840×2160" } Chip { text: "23.976p" } Chip { text: "S-Log3 › Rec.709" }
            Chip { kind: "tag"; text: "has faces"; dotColor: Theme.text2 } Chip { kind: "tag"; text: "anamorphic"; dotColor: Theme.text2 }
            Chip { kind: "tag"; text: "needs attention"; dotColor: Theme.warn }
            Chip { kind: "context"; icon: "film"; text: "C015 swing close-up"; removable: true }
            Chip { kind: "context"; icon: "sequence"; text: "String-out shoot 1"; removable: true; demoState: "hover" }
            Chip { kind: "context"; icon: "range"; text: "00:00:41 – 01:12"; removable: true; demoState: "focus" }
            Chip { kind: "attach"; icon: "attach"; text: "reference_look.jpg"; removable: true }
            Chip { text: "disabled"; enabled: false }
        }

        // ------------------------------------------------------------ progress
        Sec { text: "Progress · spinner · search · menu · tooltip" }
        Row { spacing: Theme.space6
            Cell { caption: "ProgressBar 40 %"; ProgressBar { value: 0.4; width: 140 } }
            Cell { caption: "agent tone"; ProgressBar { value: 0.75; tone: "agent"; width: 140 } }
            Cell { caption: "warn"; ProgressBar { value: 0.6; tone: "warn"; width: 140 } }
            Cell { caption: "indeterminate"; ProgressBar { indeterminate: true; width: 140 } }
            Cell { caption: "Spinner"; Spinner {} }
            Cell { caption: "BusyDots"; BusyDots {} }
        }
        Row { spacing: Theme.space6
            Cell { caption: "SearchField"; SearchField { placeholder: "Search clips, tags, spoken words"; width: 260 } }
            Cell { caption: "focus, with results"; SearchField { width: 260; text: "swing"; resultText: "3 clips"; demoState: "focus" } }
            Cell { caption: "disabled"; SearchField { width: 180; enabled: false; placeholder: "Search" } }
        }
        Row { spacing: Theme.space6; height: 200
            Cell { caption: "Menu (opened)"
                Item { id: menuHost; width: Theme.menuWidth; height: 160
                    Menu { id: menu; items: [{ text: "Open in viewer", shortcut: "Space" }, { text: "Add to timeline", shortcut: "E" },
                                             { text: "Show in string-out" }, { separator: true }, { text: "Favourite", checked: true, shortcut: "F" },
                                             { text: "Tags…", shortcut: "⌘K" }, { separator: true }, { text: "Reject", destructive: true }]
                           } Timer { interval: 400; running: true; onTriggered: { menu.popup(0, 0); menu.currentIndex = 1 } } } }
            Cell { caption: "Tooltip (shown)"
                Item { width: 280; height: 40
                    Tooltip { id: demoTip; text: "Merge into the sequence"; shortcut: "⌘↩"; delay: 0; x: 0; y: 0 }
                    Timer { interval: 400; running: true; onTriggered: demoTip.shown = true } } }
        }

        // ------------------------------------------------------------ numbers
        Sec { text: "Slider and number"; detail: "drag · Option fine · scrub the number · click to type · double-click resets" }
        Column { spacing: Theme.space1; Layout.preferredWidth: 560
            Slider { width: 560; label: "Exposure"; from: -2; to: 2; value: 0.35; unit: "st" }
            Slider { width: 560; label: "Contrast"; from: -1; to: 1; value: 0 }
            Slider { width: 560; label: "Temperature"; from: -2000; to: 2000; step: 10; decimals: 0; value: 640; gradient: "temperature"
                     format: function (v) { return Math.round(5600 + v) + " K" } }
            Slider { width: 560; label: "Tint"; from: -1; to: 1; value: 0.04; gradient: "tint" }
            Slider { width: 560; label: "Focused"; from: -1; to: 1; value: -0.4; demoState: "focus" }
            Slider { width: 560; label: "Dragging"; from: -1; to: 1; value: 0.2; demoState: "drag" }
            Slider { width: 560; label: "Typing"; from: -1; to: 1; value: 0.12; demoState: "edit" }
            Slider { width: 560; label: "Applying"; from: -1; to: 1; value: 0.3; busy: true }
            Slider { width: 560; label: "Disabled"; from: -1; to: 1; value: 0.5; enabled: false }
            Slider { width: 560; label: "Saturation"; from: 0; to: 2; defaultValue: 1; value: 1.1; bipolar: false }
        }
        Row { spacing: Theme.space6
            Cell { caption: "NumberField"; NumberField { value: -3.5; unit: "dB"; signed: true; decimals: 1; step: 0.1 } }
            Cell { caption: "default value (dim)"; NumberField { value: 0 } }
            Cell { caption: "editing"; NumberField { value: 0.12; demoState: "edit" } }
            Cell { caption: "focus"; NumberField { value: 1; demoState: "focus" } }
            Cell { caption: "disabled"; NumberField { value: 1; enabled: false } }
        }

        // ------------------------------------------------------------ colour
        Sec { text: "White balance · wheels · scopes" }
        Row { spacing: Theme.space6
            Cell { caption: "TempTintPad  " + pad.kelvin() + " K"; TempTintPad { id: pad; temp: 0.32; tint: 0.12 } }
            Cell { caption: "focus"; TempTintPad { temp: -0.4; tint: -0.2; demoState: "focus" } }
            Cell { caption: "ColorWheel ×3 (behind a disclosure in the colour card)"
                Row { spacing: Theme.space4
                    ColorWheel { label: "Shadows" }
                    ColorWheel { label: "Mid-tones"; bx: 0.25; by: 0.2; level: 0.1 }
                    ColorWheel { label: "Highlights"; bx: -0.3; by: -0.15; level: -0.2 } } }
        }
        Row { spacing: Theme.space6
            Cell { caption: "Waveform"; Waveform { source: g.assets + "waveform.png" } }
            Cell { caption: "Vectorscope, skin band 113–133°, marker at 128°"
                Vectorscope { id: vec; skinHue: 128
                    points: { var p = []; for (var i = 0; i < 60; ++i) { var a = (118 + (i % 13)) * Math.PI / 180, r = 0.05 + (i % 7) * 0.012
                              p.push({ cb: r * Math.cos(a), cr: r * Math.sin(a) }) } return p } } }
            Cell { caption: "skin readout"
                Row { spacing: Theme.space3; height: Theme.rowHeight
                    Rectangle { width: Theme.iconSize; height: width; radius: Theme.radiusSmall; color: Theme.skinLine; anchors.verticalCenter: parent.verticalCenter }
                    UiText { text: "Skin"; anchors.verticalCenter: parent.verticalCenter }
                    UiText { role: "value"; anchors.verticalCenter: parent.verticalCenter
                             text: (vec.skinOffset(128) > 0 ? "+" : "") + vec.skinOffset(128) + "° from the line, towards yellow" } } }
        }

        // ------------------------------------------------------------ pictures
        Sec { text: "Pictures"; detail: "FrameImage · FilmStrip (skim and strip)" }
        Row { spacing: Theme.space6
            Cell { caption: "loading"; FrameImage { width: 160; placeholder: "No frame yet" } }
            Cell { caption: "loaded"; FrameImage { width: 160; source: g.assets + "frame_0.jpg" } }
            Cell { caption: "selected"; FrameImage { width: 160; source: g.assets + "frame_2.jpg"; selected: true } }
            Cell { caption: "badges"; FrameImage { width: 160; source: g.assets + "frame_1.jpg"; badge: "1.6×"; label: "C021 Steps"; attention: true } }
            Cell { caption: "anamorphic 2.39"; FrameImage { width: 200; aspect: 2.39; source: g.assets + "frame_3.jpg"; fill: true } }
        }
        Row { spacing: Theme.space6
            Cell { caption: "FilmStrip skim (pointer at 60 %)"; FilmStrip { width: 200; source: g.assets + "strip_0.jpg"; skimAt: 0.6; duration: 11 } }
            Cell { caption: "at rest"; FilmStrip { width: 160; source: g.assets + "strip_1.jpg" } }
            Cell { caption: "strip with edit point"
                FilmStrip { mode: "strip"; width: 520; source: g.assets + "strip_0.jpg"; marker: 0.55; markerColor: Theme.select } }
        }

        // ------------------------------------------------------------ conversation pieces
        Sec { text: "Conversation"; detail: "your block · the agent's voice · tool activity" }
        Rectangle { Layout.fillWidth: true; Layout.preferredHeight: userCol.implicitHeight + 2 * Theme.space4; color: Theme.panelAlt; radius: Theme.radiusSmall
            Rectangle { width: Theme.stripeWidth; height: parent.height; color: Theme.userMark }
            Column { id: userCol; x: Theme.space5; y: Theme.space4; width: parent.width - 2 * Theme.space5; spacing: Theme.space1
                UiText { role: "meta"; text: "You  10:11" }
                UiText { role: "body"; width: parent.width; text: "The beach scene is too long. Tighten it and make it a bit warmer." } } }
        Column { Layout.fillWidth: true; spacing: Theme.space2
            UiText { role: "agent"; width: Math.min(parent.width, Theme.bubbleMaxWidth)
                     text: "I made a proposal on a copy of the beach sequence, so the original stays as it is. Three looks for the warmth are below; pick one or tell me what to change." }
            ToolLine { width: 640; tool: "proposal.create"; args: "beach, 'tighten'"; status: "ok"; ms: 240; cardId: "c1"; cardTitle: "Proposal"; cardKind: "proposal" }
            ToolLine { width: 640; tool: "grade.options"; args: "scene 3, 4 looks"; status: "ok"; ms: 1840; cardId: "c2"; cardTitle: "Grade options"; cardKind: "grade-options" }
            ToolLine { width: 640; tool: "sequence.trim"; args: "cut 7, -3 frames"; status: "running" }
            ToolLine { width: 640; tool: "audio.measure"; args: "string-out shoot 4"; status: "error"; ms: 90 }
        }

        // ------------------------------------------------------------ cards
        Sec { text: "Cards"; detail: "CardFrame: icon per kind, state stripe, outcome line when collapsed, pin, busy overlay" }
        ColumnLayout { Layout.preferredWidth: 760; spacing: Theme.space3
            CardFrame {
                Layout.fillWidth: true; kind: "color"; title: "Colour · C015 swing close-up"; subtitle: "on: option B, warm morning"
                animateAppear: false
                actions: [ Segmented { model: ["Shot", "Scene", "Option"] } ]
                ColumnLayout {
                    width: parent.width; spacing: Theme.space3
                    RowLayout { Layout.fillWidth: true; spacing: Theme.space3
                        FrameImage { Layout.preferredWidth: 440; Layout.preferredHeight: 248; source: g.assets + "frame_0.jpg"; fill: false }
                        ColumnLayout { spacing: Theme.space3; Layout.fillWidth: true
                            Waveform { Layout.fillWidth: true; Layout.preferredHeight: 118; source: g.assets + "waveform.png" }
                            Vectorscope { Layout.alignment: Qt.AlignHCenter; Layout.preferredWidth: 122; Layout.preferredHeight: 122; skinHue: 121 } } }
                    Row { spacing: Theme.space2
                        Repeater { model: 4; FrameImage { width: 104; source: g.assets + "frame_" + index + ".jpg"; selected: index === 0 } } }
                    RowLayout { Layout.fillWidth: true; spacing: Theme.space4
                        Button { text: "Pick neutral"; icon: "eyedropper" }
                        UiText { text: "Skin  −2° from the line"; role: "value" }
                        Item { Layout.fillWidth: true }
                        Button { variant: "quiet"; text: "Reset to technical"; icon: "reset" }
                        Button { text: "Copy to scene"; icon: "copy" } }
                    RowLayout { Layout.fillWidth: true; spacing: Theme.space5
                        TempTintPad { temp: 0.32; tint: 0.05; Layout.alignment: Qt.AlignTop }
                        Column { Layout.fillWidth: true; spacing: Theme.space1
                            Slider { width: parent.width; label: "Temperature"; from: -2000; to: 2000; step: 10; decimals: 0; value: 640; gradient: "temperature"
                                     format: function (v) { return Math.round(5600 + v) + " K" } }
                            Slider { width: parent.width; label: "Tint"; from: -1; to: 1; value: 0.05; gradient: "tint" }
                            Slider { width: parent.width; label: "Exposure"; from: -2; to: 2; value: 0.15; unit: "st" }
                            Slider { width: parent.width; label: "Contrast"; from: -1; to: 1; value: 0.06 }
                            Slider { width: parent.width; label: "Saturation"; from: -1; to: 1; value: 0.05 }
                            Slider { width: parent.width; label: "Highlights"; from: -1; to: 1; value: -0.2 } } }
                    Disclosure { text: "Three-way balance"; detail: "mid-tones changed" }
                }
            }
            CardFrame { Layout.fillWidth: true; kind: "trim"; title: "Trim · cut 7"; cardState: "done"; animateAppear: false
                        summary: "Moved the cut 3 frames earlier (C015 → C016)"; Item { width: 1; height: 40 } }
            CardFrame { Layout.fillWidth: true; kind: "proposal"; title: "Proposal · tighten the beach"; cardState: "done"; animateAppear: false
                        summary: "Merged: beach 4:10 to 1:32; the previous version is in Versions"; Item { width: 1; height: 40 } }
            CardFrame { Layout.fillWidth: true; kind: "task"; title: "Task · tighten the beach"; subtitle: "in 'Beach (proposal: tighten)'"
                        cardState: "running"; animateAppear: false; ui: ({ pinned: true })
                        ColumnLayout { width: parent.width; spacing: Theme.space2
                            ProgressBar { Layout.fillWidth: true; indeterminate: true; tone: "agent" }
                            UiText { role: "agent"; text: "Choosing between two takes of the wave shot" }
                            Button { variant: "quiet"; text: "Cancel" } } }
            CardFrame { Layout.fillWidth: true; kind: "grade-options"; title: "Grade options · scene 3"; subtitle: "4 looks × 4 shots"
                        cardState: "live"; busyOverlay: true; busyText: "Refining B: warmer, softer blacks"; animateAppear: false
                        Grid { columns: 4; spacing: Theme.space2
                            Repeater { model: 8; FrameImage { width: 176; source: g.assets + "frame_" + (index % 4) + ".jpg"; selected: index < 4 } } } }
            CardFrame { Layout.fillWidth: true; kind: "audio"; title: "Audio levels"; subtitle: "string-out shoot 4"; cardState: "error"; animateAppear: false
                        UiText { role: "label"; color: Theme.danger; text: "Could not measure 2 clips: the audio stream is missing." } }
            CardFrame { Layout.fillWidth: true; kind: "setup"; title: "Set-up"; subtitle: "done by the agent; override any row"; animateAppear: false; cardState: "pending"
                        Column { width: parent.width
                            KeyValueRow { width: parent.width; key: "Frame format"; value: "3840×2160 UHD 16:9"; by: "agent" }
                            KeyValueRow { width: parent.width; key: "Frame rate"; value: "23.976p"; by: "agent" }
                            KeyValueRow { width: parent.width; key: "Colour"; value: "S-Log3 › Rec.709 base grade"; by: "user"; Button { small: true; variant: "quiet"; text: "Change" } }
                            KeyValueRow { width: parent.width; key: "De-squeeze"; value: "1.6× on 15 clips, 2 uncertain"; tone: "warn"; by: "agent"
                                          Toggle { checked: true } } } }
        }

        // ------------------------------------------------------------ empty state
        Sec { text: "Empty state" }
        EmptyState {
            Layout.preferredWidth: 560; Layout.preferredHeight: 300
            icon: "drop"; title: "Drop footage to begin"
            text: "Drop a card, a folder or a few clips anywhere on this column. I will sort them into shoots and set up the project while you tell me what you want to make."
            hints: ["“A two-minute film of the beach day, calm”", "“Match the colour of the kitchen shots”"]
            Button { text: "Choose footage"; icon: "folder"; variant: "primary" }
        }
    }
}
