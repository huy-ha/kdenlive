/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import QtQuick.Layouts
import ".."
import "Tools.js" as Tools

// The root type of every card (cards/<Kind>Card.qml): a docked inspector section.
//   [stripe][>][icon] Title   meta / applies-to ............ [state] [actions] [pin]
//   body (the card's content, the default property)
// The chat sets the "set by the chat" properties; the card puts its content inside and reports its height through
// implicitHeight, which follows the content and animates on collapse / expand. See src/agent/DESIGN.md.
//   CardFrame { title: "Audio levels"; subtitle: "String-out shoot 2"; summary: "Normalised 14 clips to -23 LUFS"
//               ColumnLayout { width: parent.width; ... } }
Rectangle {
    id: frame
    // VoiceOver: each card is a group named by its title; its title bar is the button that folds it
    Accessible.role: Accessible.Grouping
    Accessible.name: frame.title + (frame.subtitle.length ? ", " + frame.subtitle : "")
    Accessible.description: frame.expanded ? "" : frame.summary
    // ---- set by the chat (read only for the card)
    property string cardId: ""
    property string kind: ""
    property var payload: ({})
    property string cardState: "live"     // live | pending | running | done | superseded | error | interrupted
    property var ui: ({})                 // this card's persisted UI state (see saveUi)
    property string taskId: ""
    property bool agentBusy: false        // the agent is working (chat.busy)
    // ---- set by the card
    property string title: payload && payload.title ? payload.title : kind
    property string subtitle: payload && payload.subtitle ? payload.subtitle : ""   // the meta line: what it applies to
    property string summary: payload && payload.summary ? payload.summary : ""      // the one-line outcome when collapsed
    property string icon: payload && payload.icon ? payload.icon : (kind.length ? kind : "placeholder")
    property bool showHeader: true
    property bool collapsible: true
    property bool pinnable: true
    property bool standInCard: false      // CollapsedCard: a header-only stand-in for a folded card
    property bool busyOverlay: false      // the body is being recomputed: dims it under a spinner (input still passes)
    property string busyText: ""
    property bool animateAppear: true     // the chat sets false for delegates re-created by scrolling
    property int bodyPadding: Theme.margin
    // expanded: persisted in ui.expanded; by default finished cards (done, superseded) collapse to their outcome line
    property bool expanded: ui && ui.expanded !== undefined ? ui.expanded : !(cardState === "done" || cardState === "superseded")
    property bool pinned: ui && ui.pinned === true
    // true while one of this card's own tool calls is in flight (managed by call())
    readonly property bool pending: _inFlight > 0
    // cards must not offer edits when their state is final
    readonly property bool interactive: cardState === "live" || cardState === "pending" || cardState === "running"
    readonly property bool narrow: width < Theme.narrowWidth
    default property alias content: body.data
    property alias headerExtras: extras.data
    property alias actions: extras.data
    property int _inFlight: 0
    signal pinToggled(bool pinned)
    signal expandToggled(bool expanded)

    // Call a tool as the user, tagged with this card's task. Returns a promise.
    function call(tool, args) {
        _inFlight++
        var p = Tools.call(chat, tool, args, { taskId: taskId, origin: "qml:" + kind })
        p.then(function () { frame._inFlight-- }, function () { frame._inFlight-- })
        return p
    }
    // Persist UI state (shallow merge); it comes back as ui after a restart.
    function saveUi(patch) { if (typeof chat !== "undefined" && chat && cardId.length) chat.setCardUi(cardId, patch) }
    // Tell the agent what the artist did here (a choice, a selection); traced.
    function emitEvent(name, data) { if (typeof chat !== "undefined" && chat) chat.cardEvent(cardId, name, data || ({})) }
    function setExpanded(e) {
        if (!collapsible) return
        expanded = e
        // folding keeps the header as shown, so the chat can stand in a header-only card for it (CollapsedCard)
        saveUi(e ? { expanded: e } : { expanded: e, lastTitle: title, lastSubtitle: subtitle, lastSummary: summary })
        expandToggled(e)
    }
    // a card folded by default (finished) records its header once, for the same reason
    function _recordHeader() {
        if (expanded || !cardId.length || standInCard) return
        if (ui && ui.lastTitle === title && ui.lastSubtitle === subtitle && ui.lastSummary === summary) return
        saveUi({ lastTitle: title, lastSubtitle: subtitle, lastSummary: summary })
    }
    // a Timer, not Qt.callLater: it dies with the card (a card destroyed in between must not be called)
    Timer { id: headerTimer; interval: 0; onTriggered: frame._recordHeader() }
    onExpandedChanged: if (!expanded) headerTimer.restart()
    onSummaryChanged: if (!expanded) headerTimer.restart()
    function setPinned(p) { pinned = p; saveUi({ pinned: p }); pinToggled(p) }

    readonly property string stateWord: ({ pending: "Waiting for you", running: "Working", done: "Done", error: "Failed",
                                           superseded: "Replaced", interrupted: "Interrupted" })[cardState] || ""

    implicitWidth: Theme.cardMaxWidth
    implicitHeight: (showHeader ? bar.height : 0) + clipper.height
    radius: Theme.radius
    color: Theme.panel
    border.width: Theme.borderWidth
    border.color: Theme.hairline
    clip: true
    opacity: (cardState === "superseded" ? Theme.dimmedOpacity : 1) * appearOpacity
    property real appearOpacity: 1
    property real appearShift: 0
    transform: Translate { y: frame.appearShift }
    Component.onCompleted: {
        if (animateAppear && Theme.motionScale > 0) appear.start()
        if (!expanded) headerTimer.restart()
    }
    ParallelAnimation {
        id: appear
        NumberAnimation { target: frame; property: "appearOpacity"; from: 0; to: 1; duration: Theme.duration; easing.type: Theme.easing }
        NumberAnimation { target: frame; property: "appearShift"; from: Theme.appearRise; to: 0; duration: Theme.duration; easing.type: Theme.easing }
    }

    // ---------------------------------------------------------------- title bar
    FocusScope {
        id: bar
        Accessible.role: Accessible.Button
        Accessible.name: frame.title + (frame.expanded ? ", expanded" : ", collapsed")
        Accessible.focusable: true
        Accessible.onPressAction: frame.setExpanded(!frame.expanded)
        visible: frame.showHeader
        width: parent.width
        height: frame.showHeader ? Theme.titleBarHeight : 0
        activeFocusOnTab: frame.collapsible
        Keys.onSpacePressed: frame.setExpanded(!frame.expanded)
        Keys.onRightPressed: if (!frame.expanded) frame.setExpanded(true)
        Keys.onLeftPressed: if (frame.expanded) frame.setExpanded(false)
        Rectangle { anchors.fill: parent; color: barMouse.containsMouse && frame.collapsible ? Theme.controlHover : Theme.bar
                    Behavior on color { ColorAnimation { duration: Theme.durationFast } } }
        Rectangle { anchors.bottom: parent.bottom; width: parent.width; height: Theme.borderWidth; color: Theme.edge; visible: clipper.height > 0 }
        Rectangle {   // the state stripe
            width: Theme.stripeWidth; height: parent.height
            color: Theme.stateColor(frame.cardState)
            Behavior on color { ColorAnimation { duration: Theme.duration } }
        }
        MouseArea { id: barMouse; anchors.fill: parent; hoverEnabled: true; enabled: frame.collapsible
                    onClicked: { bar.forceActiveFocus(); frame.setExpanded(!frame.expanded) } }
        RowLayout {
            anchors { fill: parent; leftMargin: Theme.space3; rightMargin: Theme.space2 }
            spacing: Theme.space2
            Icon {
                visible: frame.collapsible
                name: "chevron-right"; size: Theme.iconSize - 4
                color: Theme.text2
                rotation: frame.expanded ? 90 : 0
                Behavior on rotation { NumberAnimation { duration: Theme.duration; easing.type: Theme.easing } }
            }
            Item {
                Layout.preferredWidth: Theme.iconSize; Layout.preferredHeight: Theme.iconSize
                Icon { anchors.centerIn: parent; name: frame.icon; visible: !kindSpinner.running
                       color: frame.cardState === "error" ? Theme.danger : Theme.text2 }
                Spinner { id: kindSpinner; anchors.centerIn: parent; running: frame.pending || frame.cardState === "running"; color: Theme.agentMark }
            }
            UiText {
                id: titleText
                text: frame.title
                role: "title"
                Layout.maximumWidth: Math.max(Theme.thumbWidth / 2, bar.width * 0.55)
            }
            UiText {   // meta line when expanded, outcome when collapsed
                Layout.fillWidth: true
                text: !frame.expanded && frame.summary.length ? frame.summary : frame.subtitle
                color: !frame.expanded && frame.summary.length ? Theme.textPrimary : Theme.text3
                font.features: { "tnum": 1 }
            }
            UiText {
                visible: frame.stateWord.length > 0 && !(frame.cardState === "done" && !frame.expanded && frame.summary.length)
                text: frame.stateWord
                color: frame.cardState === "error" ? Theme.danger : frame.cardState === "interrupted" ? Theme.warn
                     : frame.cardState === "running" ? Theme.agentMark : Theme.text3
            }
            Row { id: extras; spacing: Theme.space1; Layout.alignment: Qt.AlignVCenter }
            IconButton {
                visible: frame.pinnable && (barMouse.containsMouse || frame.pinned || activeFocus || hovered)
                icon: frame.pinned ? "pinned" : "pin"
                small: true
                checked: frame.pinned
                tooltip: frame.pinned ? "Unpin" : "Pin above the conversation"
                onClicked: frame.setPinned(!frame.pinned)
            }
        }
        Rectangle { anchors.fill: parent; color: "transparent"; radius: Theme.radius; border.width: Theme.focusWidth
                    border.color: Theme.focusRing; visible: bar.activeFocus && Theme.keyboardFocus }
    }

    // ---------------------------------------------------------------- body
    Item {
        id: clipper
        anchors.top: frame.showHeader ? bar.bottom : frame.top
        width: parent.width
        clip: true
        height: frame.expanded || !frame.collapsible || !frame.showHeader ? body.implicitHeight + 2 * frame.bodyPadding : 0
        Behavior on height { NumberAnimation { duration: Theme.durationSlow; easing.type: Theme.easing } }
        Item {
            id: body
            x: frame.bodyPadding
            y: frame.bodyPadding
            width: parent.width - 2 * frame.bodyPadding
            implicitHeight: childrenRect.height
            height: implicitHeight
            opacity: frame.expanded || !frame.collapsible || !frame.showHeader ? (frame.busyOverlay ? Theme.dimmedOpacity : 1) : 0
            visible: clipper.height > 0          // folded: nothing of the body is drawn
            Behavior on opacity { NumberAnimation { duration: Theme.durationFast; easing.type: Theme.easing } }
        }
        Rectangle {   // busy plate: readable over pictures
            visible: frame.busyOverlay && clipper.height > 0
            anchors.centerIn: parent
            width: busyRow.implicitWidth + 2 * Theme.space5
            height: Theme.controlHeightLarge
            radius: Theme.radiusLarge
            color: Theme.scrim
            Row {
                id: busyRow
                anchors.centerIn: parent
                spacing: Theme.space3
                Spinner { running: parent.visible; anchors.verticalCenter: parent.verticalCenter; color: Theme.textPrimary }
                UiText { text: frame.busyText; color: Theme.textPrimary; visible: text.length > 0; anchors.verticalCenter: parent.verticalCenter }
            }
        }
    }
}
