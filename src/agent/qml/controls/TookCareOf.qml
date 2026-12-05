/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import QtQuick.Layouts
import ".."

// "Took care of N things": what the assistant did by itself, as ONE folded teal-dot line (design-wall "Taken care
// of", design-assistant's list). Unfolded: one plain sentence per item, each with its own quiet Undo (and Compare or
// Listen where that means something). An undo here is a compensating operation on the thing the item touched, run as
// the artist's own action (rule 3): Command-Z never reaches back past the artist's edits to remove an automatic fix.
// Used by the set-up card first; later stages fill it with sound and cut hygiene, so nothing here is about set-up.
//   items [{id, text, why?, undo? {tool, args}, redo? {tool, args}, compare? {tool, args}, listen? {tool, args}}]
//   states {id: "done" | "undone" | "working" | "failed" | "elsewhere"}   (from the film itself, so lines follow undo)
//   errors {id: sentence}                                                 (a failed undo, in film words)
//   enabled: false freezes the buttons (a superseded card)
// Rows have a fixed height: nothing moves under the pointer when a state changes.
ColumnLayout {
    id: tc
    objectName: "tookCareOf"
    property var items: []
    property var states: ({})
    property var errors: ({})
    property bool expanded: false
    property string elsewhereText: "in scenes that aren't open"
    signal toggled(bool expanded)
    signal undoRequested(var item)
    signal redoRequested(var item)
    signal compareRequested(var item)
    signal listenRequested(var item)
    spacing: 0
    visible: items.length > 0

    readonly property int count: items.length
    readonly property int undone: { var n = 0; for (var i = 0; i < items.length; ++i) if (states[items[i].id] === "undone") n++; return n }

    Item {   // the folded line
        Layout.fillWidth: true
        implicitHeight: Theme.rowHeight
        Row {
            id: line
            anchors.verticalCenter: parent.verticalCenter
            spacing: Theme.space3
            Rectangle { width: Theme.space3; height: width; radius: width / 2; color: Theme.agentMark; anchors.verticalCenter: parent.verticalCenter }
            UiText {
                anchors.verticalCenter: parent.verticalCenter
                color: Theme.textPrimary
                text: "Took care of " + (tc.count === 1 ? "one thing" : tc.count + " things")
            }
            UiText {
                anchors.verticalCenter: parent.verticalCenter
                visible: tc.undone > 0
                color: Theme.text3
                text: "· " + tc.undone + " undone"
            }
            Icon {
                anchors.verticalCenter: parent.verticalCenter
                name: "chevron-right"; size: Theme.iconSize - 4; color: lineArea.containsMouse ? Theme.textPrimary : Theme.text3
                rotation: tc.expanded ? 90 : 0
                Behavior on rotation { NumberAnimation { duration: Theme.duration; easing.type: Theme.easing } }
            }
        }
        MouseArea {
            id: lineArea
            anchors.fill: parent
            hoverEnabled: true
            cursorShape: Qt.PointingHandCursor
            onClicked: { tc.expanded = !tc.expanded; tc.toggled(tc.expanded) }
        }
        Accessible.role: Accessible.Button
        Accessible.name: "Took care of " + tc.count + " things"
        Accessible.description: tc.expanded ? "expanded" : "collapsed"
    }

    Repeater {
        model: tc.expanded ? tc.items : []
        Item {
            id: it
            objectName: "tookCareItem_" + modelData.id
            Layout.fillWidth: true
            implicitHeight: Theme.rowHeight + (errText.visible ? errText.implicitHeight : 0)
            readonly property string st: tc.states[modelData.id] || "done"
            readonly property bool off: st === "undone"
            RowLayout {
                id: rowLine
                anchors { left: parent.left; right: parent.right; top: parent.top }
                height: Theme.rowHeight
                anchors.leftMargin: Theme.space5
                spacing: Theme.space3
                Item {
                    Layout.preferredWidth: Theme.space3; Layout.preferredHeight: Theme.rowHeight
                    Rectangle { anchors.centerIn: parent; visible: it.st !== "working"; width: Theme.space2; height: width; radius: width / 2
                                color: it.st === "failed" ? Theme.danger : it.off ? Theme.knobOff : Theme.agentMark }
                    Spinner { anchors.centerIn: parent; running: it.st === "working"; visible: running; color: Theme.agentMark; size: Theme.space4 }
                }
                UiText {
                    Layout.fillWidth: true
                    text: modelData.text + (it.st === "elsewhere" ? " (" + tc.elsewhereText + ")" : "")
                    color: it.off || it.st === "elsewhere" ? Theme.text3 : Theme.textPrimary
                    font.strikeout: it.off
                    elide: Text.ElideRight
                    MouseArea { id: whyArea; anchors.fill: parent; hoverEnabled: !!modelData.why; acceptedButtons: Qt.NoButton }
                    Tooltip { text: modelData.why || ""; shown: whyArea.containsMouse && !!modelData.why }
                }
                Button {
                    visible: !!modelData.compare && !it.off && it.st !== "elsewhere"
                    enabled: tc.enabled && it.st !== "working"
                    small: true; variant: "quiet"; text: "Compare"
                    onClicked: tc.compareRequested(modelData)
                }
                Button {
                    visible: !!modelData.listen && !it.off && it.st !== "elsewhere"
                    enabled: tc.enabled && it.st !== "working"
                    small: true; variant: "quiet"; text: "Listen"
                    onClicked: tc.listenRequested(modelData)
                }
                Button {
                    objectName: "tookCareUndo_" + modelData.id
                    visible: !!(it.off ? modelData.redo : modelData.undo) && it.st !== "elsewhere"
                    enabled: tc.enabled && it.st !== "working"
                    small: true; variant: "quiet"
                    text: it.off ? "Redo" : "Undo"
                    onClicked: it.off ? tc.redoRequested(modelData) : tc.undoRequested(modelData)
                }
            }
            UiText {
                id: errText
                anchors { left: parent.left; right: parent.right; top: rowLine.bottom; leftMargin: Theme.space5 + Theme.space3 + Theme.space3 }
                visible: !!tc.errors[modelData.id]
                text: tc.errors[modelData.id] || ""
                color: Theme.danger
                wrapMode: Text.Wrap
            }
        }
    }
}
