/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import QtQuick.Layouts
import ".."
import "../controls"

// models: which model does which kind of work (chatting, editing, colour), the artist's choice (README 9.13). Posted
// by app.models or after app.choose_model; a click on a name stores the choice (app.choose_model as the artist) and the
// next request uses it. Rows set for this session from outside cannot be changed here.
// payload:
//   roles      [{role, label, model, name, fixed, follows}]
//   models     [{id, name, line}]
//   budget     one line when a costlier model is chosen ("Fable 5.2 costs more: each request still stops at $1.50.")
//   perTaskUsd the limit per request
CardFrame {
    id: card
    readonly property var p: payload || ({})
    readonly property var mcRoles: p.roles || []
    readonly property var mcModels: p.models || []
    property string mcStatus: ""

    title: "Who does the work"
    icon: "sparkle"
    subtitle: "Your choice, from the next request"
    pinnable: true
    summary: mcRoles.map(function (r) { return r.label + ": " + r.name }).join(" · ")

    function choose(role, model) {
        if (!interactive || pending) return
        mcStatus = ""
        call("app.choose_model", { role: role, model: model }).then(function () {
            emitEvent("chosen", { role: role, model: model })
        }, function (e) { card.mcStatus = card.artistError(e, "That did not change") })
    }

    ColumnLayout {
        width: parent.width
        spacing: Theme.space3

        Repeater {
            model: card.mcRoles
            delegate: ColumnLayout {
                id: roleRow
                required property var modelData
                Layout.fillWidth: true
                spacing: Theme.space2
                RowLayout {
                    Layout.fillWidth: true
                    UiText { text: roleRow.modelData.label; role: "label" }
                    UiText {
                        Layout.fillWidth: true
                        role: "meta"
                        elide: Text.ElideRight
                        text: roleRow.modelData.fixed ? "set for this session"
                            : roleRow.modelData.follows ? "same as editing" : ""
                    }
                    Button {
                        objectName: "likeEditing"
                        small: true
                        text: "Same as editing"
                        // always laid out (keeps the height); shown only when colour has its own choice
                        opacity: roleRow.modelData.role === "colour" && !roleRow.modelData.follows && !roleRow.modelData.fixed ? 1 : 0
                        enabled: opacity > 0 && card.interactive && !card.pending
                        visible: roleRow.modelData.role === "colour"
                        onClicked: card.choose("colour", "usual")
                    }
                }
                Flow {
                    Layout.fillWidth: true
                    spacing: Theme.space2
                    Repeater {
                        model: card.mcModels
                        delegate: Button {
                            required property var modelData
                            objectName: "pick-" + roleRow.modelData.role + "-" + modelData.name.split(" ")[0].toLowerCase()
                            small: true
                            text: modelData.name
                            primary: roleRow.modelData.model === modelData.id
                            enabled: card.interactive && !card.pending && !roleRow.modelData.fixed
                            tooltip: modelData.line
                            onClicked: if (!primary) card.choose(roleRow.modelData.role, modelData.id)
                        }
                    }
                }
            }
        }

        Rectangle { Layout.fillWidth: true; implicitHeight: Theme.borderWidth; color: Theme.hairline }

        Repeater {
            model: card.mcModels
            delegate: UiText {
                required property var modelData
                Layout.fillWidth: true
                role: "meta"
                wrapMode: Text.Wrap
                text: modelData.name + ": " + modelData.line
            }
        }

        UiText {   // one reserved line: the limit per request when a costlier model is chosen, or a problem
            objectName: "budgetLine"
            Layout.fillWidth: true
            elide: Text.ElideRight
            color: card.mcStatus.length ? Theme.danger : Theme.textSecondary
            text: card.mcStatus.length ? card.mcStatus
                : (card.p.budget || "") .length ? card.p.budget
                : "Each request stops at $" + Number(card.p.perTaskUsd || 1.5).toFixed(2) + "."
        }
    }
}
