/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import QtQuick.Layouts
import ".."
import "../controls"

// Shown for any card kind that has no cards/<Kind>Card.qml yet: the kind, the payload's fields, and optional action
// buttons (payload.actions = [{label, tool, args, primary}]) that call tools, so a card's protocol can be tried early.
CardFrame {
    id: card
    title: payload.title || ("Card: " + kind)
    subtitle: payload.subtitle || (kind === "placeholder" ? "" : "no " + kind + " card is installed; showing the payload")
    property string lastResult: ""

    ColumnLayout {
        width: parent.width
        spacing: Theme.spacing

        Text {
            Layout.fillWidth: true
            visible: !!card.payload.text
            text: card.payload.text || ""
            color: Theme.text
            wrapMode: Text.Wrap
            font.family: Theme.fontFamily
            font.pixelSize: Theme.fontSize
        }
        Grid {
            Layout.fillWidth: true
            columns: 2
            columnSpacing: Theme.spacingLarge
            rowSpacing: Theme.spacingSmall
            Repeater {
                model: Object.keys(card.payload).filter(function (k) {
                    return ["title", "subtitle", "text", "actions"].indexOf(k) < 0
                }).slice(0, 8)
                delegate: Item {
                    width: card.width / 2 - 2 * Theme.spacingLarge
                    height: keyText.implicitHeight
                    Text {
                        id: keyText
                        width: parent.width
                        text: modelData + ":  <font color='" + Theme.text + "'>" + card.brief(card.payload[modelData]) + "</font>"
                        textFormat: Text.StyledText
                        color: Theme.textTertiary
                        elide: Text.ElideRight
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fontSizeSmall
                    }
                }
            }
        }
        Flow {
            Layout.fillWidth: true
            spacing: Theme.spacing
            visible: (card.payload.actions || []).length > 0
            Repeater {
                model: card.payload.actions || []
                ChatButton {
                    text: modelData.label || modelData.tool
                    primary: !!modelData.primary
                    enabled: card.interactive
                    busy: card.pending
                    onClicked: {
                        card.saveUi({ lastAction: modelData.label || modelData.tool })
                        card.call(modelData.tool, modelData.args || ({})).then(function (result) {
                            card.lastResult = "ok: " + JSON.stringify(result).slice(0, 120)
                        }, function (error) {
                            card.lastResult = "error: " + error
                        })
                    }
                }
            }
        }
        Text {
            Layout.fillWidth: true
            visible: card.lastResult.length > 0 || !!card.ui.lastAction
            text: card.lastResult.length > 0 ? card.lastResult : ("last: " + card.ui.lastAction)
            color: Theme.textSecondary
            font.family: Theme.monoFamily
            font.pixelSize: Theme.fontSizeSmall
            elide: Text.ElideRight
        }
    }

    function brief(v) {
        if (v === null || v === undefined) return "-"
        if (Array.isArray(v)) return v.length + " items"
        if (typeof v === "object") return "{" + Object.keys(v).slice(0, 4).join(", ") + (Object.keys(v).length > 4 ? ", ..." : "") + "}"
        return String(v)
    }
}
