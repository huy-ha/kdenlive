/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import QtQuick.Layouts
import "../.."
import "../../controls"

// The pinned label of one option row: letter badge, name, one-line description, status, and the row's actions
// (Refine, Adjust, Show large). Wide layout: a block left of the frames. Narrow layout (`inline`): one line above them.
// Actions are always visible (never hover-only) but quiet; they hide when the card is read-only.
Item {
    id: ol
    Accessible.role: Accessible.StaticText
    Accessible.name: "Option " + (ol.option.letter || "") + ", " + (ol.option.name || "") + (ol.statusText ? ", " + ol.statusText : "")
    Accessible.description: ol.fullText
    property var option: ({})
    property bool inline: false
    property bool chosen: false
    property bool cursorRow: false
    property bool interactive: true
    property string status: ""          // "", "applying", "applied", "suggested", "pending", "error", "baking"
    property bool canDismiss: false     // a pending or failed row can be removed
    property bool canRetry: false       // a request of this card that got no answer can be asked again
    property string statusText: ""
    property bool large: false
    signal clicked()
    signal refine()
    signal adjust()
    signal toggleLarge()
    signal hoverChanged(bool on)
    signal dismiss()
    signal retry()
    readonly property string fullText: status === "error" && statusText.length ? statusText
                                     : (option.refinedFrom ? "From " + option.refinedFrom + ": " : "") + (option.description || "")

    readonly property bool canAct: interactive && status !== "pending" && status !== "error"
    readonly property bool showDismiss: interactive && canDismiss && (status === "pending" || status === "error")
    readonly property color statusColor: status === "applied" ? Theme.ok : status === "error" ? Theme.danger
                                       : status === "pending" || status === "applying" || status === "baking" ? Theme.agentMark : Theme.text2

    Rectangle {   // chosen row band (neutral; the frames carry the yellow)
        anchors.fill: parent
        anchors.margins: -Theme.space1
        radius: Theme.radiusSmall
        color: ol.chosen ? Theme.panelAlt : "transparent"
        Behavior on color { ColorAnimation { duration: Theme.durationFast * Theme.motionScale } }
    }
    HoverHandler { id: hov; onHoveredChanged: ol.hoverChanged(hovered) }
    TapHandler { onTapped: ol.clicked() }

    component Letter: Rectangle {
        property string letter: ""
        implicitWidth: Math.max(Theme.iconSize, lt.implicitWidth + 2 * Theme.space2)
        implicitHeight: Theme.iconSize
        radius: Theme.radiusFrame
        color: ol.chosen ? Theme.select : Theme.control
        UiText { id: lt; anchors.centerIn: parent; role: "value"; text: parent.letter; font.weight: Theme.fontWeightBold
                 color: ol.chosen ? Theme.well : Theme.textPrimary }
    }
    component StatusMark: Item {
        implicitWidth: ol.status === "" ? 0 : row.implicitWidth
        implicitHeight: Theme.iconSize
        visible: ol.status !== ""
        Row {
            id: row
            spacing: Theme.space2
            anchors.verticalCenter: parent.verticalCenter
            Rectangle { visible: ol.status === "suggested"; anchors.verticalCenter: parent.verticalCenter
                        width: sugText.implicitWidth + 2 * Theme.space2; height: sugText.implicitHeight
                        radius: Theme.radiusFrame; color: "transparent"; border.width: Theme.borderWidth; border.color: Theme.hairlineStrong
                        UiText { id: sugText; anchors.centerIn: parent; role: "meta"; color: Theme.text2; text: "Suggested" } }
            Spinner { visible: ol.status === "applying" || ol.status === "baking"; running: visible; size: Theme.iconSize - 4
                      color: Theme.agentMark; anchors.verticalCenter: parent.verticalCenter }
            BusyDots { visible: ol.status === "pending"; anchors.verticalCenter: parent.verticalCenter }
            Icon { visible: ol.status === "applied" || ol.status === "error"; name: ol.status === "applied" ? "check" : "warning"
                   color: ol.statusColor; size: Theme.iconSize - 2; anchors.verticalCenter: parent.verticalCenter }
            UiText { role: "label"; color: ol.statusColor; text: ol.statusText; visible: text.length > 0 && ol.status !== "suggested"
                     anchors.verticalCenter: parent.verticalCenter }
        }
    }
    component Actions: Row {
        spacing: 0
        visible: ol.interactive
        Button { small: true; variant: "quiet"; text: "Ask again"; visible: ol.canRetry && ol.interactive
                 tooltip: "Send the same request to the agent again"; onClicked: ol.retry() }
        IconButton { small: true; icon: "close"; visible: ol.showDismiss; tooltip: ol.status === "pending" ? "Stop waiting for this row" : "Dismiss this row"
                     onClicked: ol.dismiss() }
        Button { small: true; variant: "quiet"; text: "Refine"; visible: !ol.showDismiss
                 tooltip: "Refine " + (ol.option.letter || "") + " with a prompt"; shortcut: "R"; enabled: ol.canAct; onClicked: ol.refine() }
        Button { small: true; variant: "quiet"; text: "Adjust"; tooltip: "Adjust " + (ol.option.letter || "") + " by hand"; shortcut: "E"
                 enabled: ol.canAct; visible: !ol.showDismiss; onClicked: ol.adjust() }
        IconButton { small: true; icon: "preview"; tooltip: ol.large ? "Back to the grid" : "Show this row large"; shortcut: "L"; visible: !ol.showDismiss
                     checkable: true; checked: ol.large; enabled: ol.status !== "error"; onClicked: ol.toggleLarge() }
    }

    // wide: a block
    ColumnLayout {
        visible: !ol.inline
        anchors.fill: parent
        clip: true          // the status and action row may be wider than the label column: never draw over the frames
        spacing: Theme.space1
        RowLayout {
            Layout.fillWidth: true
            spacing: Theme.space3
            Letter { letter: ol.option.letter || "" }
            UiText { role: "label"; Layout.fillWidth: true; elide: Text.ElideRight; text: ol.option.name || ""
                     color: Theme.textPrimary; font.weight: Theme.fontWeightMedium }
            // the state sits with the name, so the action row below always has room for every action
            StatusMark { visible: ol.status !== "" && ol.status !== "error" }
        }
        UiText { id: desc; Layout.fillWidth: true; Layout.maximumWidth: ol.width; role: "label"; color: ol.status === "error" ? Theme.danger : Theme.text2
                 text: ol.fullText
                 elide: Text.ElideRight; wrapMode: Text.Wrap
                 // as many lines as fit above the status / actions row
                 maximumLineCount: Math.max(1, Math.floor((ol.height - 2 * Theme.iconSize - 3 * Theme.space1) / Math.max(1, fontInfo.pixelSize * 1.3)))
                 HoverHandler { id: descHover }
                 Tooltip { text: ol.fullText; shown: descHover.hovered && desc.truncated } }
        Item { Layout.fillHeight: true }
        RowLayout {
            Layout.fillWidth: true
            spacing: Theme.space2
            Item { Layout.fillWidth: true }
            Actions { }
        }
    }

    // narrow: one line
    RowLayout {
        visible: ol.inline
        anchors.fill: parent
        spacing: Theme.space3
        Letter { letter: ol.option.letter || "" }
        UiText { role: "label"; text: ol.option.name || ""; color: Theme.textPrimary; font.weight: Theme.fontWeightMedium
                 elide: Text.ElideRight; Layout.maximumWidth: Math.round(ol.width * 0.5) }
        UiText { id: ndesc; role: "label"; color: ol.status === "error" ? Theme.danger : Theme.text2; Layout.fillWidth: true; elide: Text.ElideRight
                 text: ol.fullText
                 HoverHandler { id: ndescHover }
                 Tooltip { text: ol.fullText; shown: ndescHover.hovered && ndesc.truncated } }
        StatusMark { visible: ol.status !== "" && ol.status !== "error" }
        Actions { }
    }
}
